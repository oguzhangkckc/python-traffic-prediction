"""Arşiv kurtarma: DB'de verisi kalmamış ama arşivlenmemiş saatler.

Bitmemiş (pending/exported/uploaded/failed) her saat için, DB'de verisi yoksa:

  yerel parquet var, sha256 archive_state ile tutuyor
      B2'de aynı nesne var (listelemedeki boyut + SHA-1; indirme yok) → yüklemeden verified → cleaned
      yoksa → yükle → doğrula → verified → cleaned       (tur başına ARCHIVE_RECOVERY_HOURS_PER_RUN)
  yerel parquet var ama sha256 tutmuyor
      pyarrow ile baştan sona okunuyor, satır sayısı archive_state.row_count ile aynı
          → sha256/boyut archive_state'e yazılır (eskisi error alanına), sonra yukarıdaki gibi
      okunamıyor ya da satır sayısı farklı
          → saat klasörü <local_dir>/_quarantine/ altına taşınır (silinmez), yerel kopyası yokmuş gibi devam
  yerel parquet yok
      B2'de nesne var  → .sha256 eşi indirme remote'undan okunup karşılaştırılır → verified → cleaned
      B2'de nesne yok (listeleme başarılı)           → lost (terminal) + tek mesajlık özet

DB'de verisi duran saatler arşivleyicinin (archive_segment_traffic) işidir.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from src.infrastructure.rclone import (
    AUTH,
    KIND_LABELS,
    QUOTA,
    RcloneError,
    RemoteFile,
    cat_file,
    classify_exception,
    download_remote,
    list_files,
)
from src.scripts.archive import config as arc_cfg
from src.scripts.archive import state as arc_state
from src.scripts.archive.checksum import read_checksum, write_checksum_file
from src.scripts.archive.pipeline import archive_one_hour, valid_local_copy
from src.scripts.archive.scheduling import HourState, is_due
from src.scripts.archive.uploader import remote_matches_local

logger = logging.getLogger(__name__)

TABLE = "segment_traffic"
HOUR = timedelta(hours=1)
BUDGET_SECONDS = 600

VERIFY_REMOTE = "verify_remote"
UPLOAD = "upload"
REMOTE_ONLY = "remote_only"
LOST = "lost"
UNKNOWN = "unknown"
RESHA = "resha"
QUARANTINE = "quarantine"
QUARANTINE_DIR = "_quarantine"

NotifyEvent = Callable[[str, str, str], Awaitable[Any]]


@dataclass(frozen=True)
class Candidate:
    hour: datetime
    status: str
    sha256: str | None
    row_count: int | None
    file_size_bytes: int | None
    retry_count: int
    last_attempt_at: datetime | None

    @classmethod
    def from_row(cls, row: Any) -> Candidate:
        return cls(row.hour_bucket, row.status, row.sha256, row.row_count, row.file_size_bytes,
                   row.retry_count or 0, row.last_attempt_at)

    def hour_state(self) -> HourState:
        return HourState(self.hour, self.status, self.retry_count, self.last_attempt_at)


def classify(local_valid: bool, remote_known: bool, remote: RemoteFile | None, remote_identical: bool) -> str:
    if local_valid:
        return VERIFY_REMOTE if remote_identical else UPLOAD
    if not remote_known:
        return UNKNOWN
    return REMOTE_ONLY if remote is not None else LOST


def parquet_row_count(path: Path) -> int:
    """Tüm row group'ları okuyarak sayar: yalnız footer'a bakmak bozuk sayfaları yakalamaz."""
    with pq.ParquetFile(path) as pf:
        return sum(pf.read_row_group(i).num_rows for i in range(pf.num_row_groups))


def inspect_mismatched(path: Path, expected_rows: int | None) -> tuple[str, str]:
    """sha256'sı archive_state ile tutmayan yerel dosya için (RESHA | QUARANTINE, açıklama)."""
    try:
        rows = parquet_row_count(path)
    except (pa.ArrowException, OSError, ValueError) as exc:
        return QUARANTINE, f"okunamıyor ({type(exc).__name__}: {str(exc)[:120]})"
    if expected_rows is None or rows != expected_rows:
        expected = "boş" if expected_rows is None else f"{expected_rows:,}"
        return QUARANTINE, f"satır sayısı tutmuyor (dosyada {rows:,}, archive_state'te {expected})"
    return RESHA, f"okunabiliyor, {rows:,} satır archive_state ile aynı"


def quarantine_hour_dir(settings: Any, hour: datetime) -> Path:
    """Saat klasörünü <local_dir>/_quarantine/ altına aynı düzenle taşır; hedef doluysa sonek ekler."""
    source = arc_cfg.local_dir_for(settings, TABLE, hour)
    root = Path(settings.local_dir)
    dest = root / QUARANTINE_DIR / source.relative_to(root)
    n = 1
    while dest.exists():
        dest = dest.with_name(f"{source.name}.{n}")
        n += 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(source, dest)
    return dest


def _fmt(hour: datetime) -> str:
    return hour.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")


def hour_ranges(hours: Iterable[datetime]) -> list[tuple[datetime, datetime]]:
    ordered = sorted(set(hours))
    ranges: list[tuple[datetime, datetime]] = []
    for h in ordered:
        if ranges and h - ranges[-1][1] == HOUR:
            ranges[-1] = (ranges[-1][0], h)
        else:
            ranges.append((h, h))
    return ranges


def _range_text(a: datetime, b: datetime) -> str:
    if a == b:
        return _fmt(a)
    if a.date() == b.date():
        return f"{_fmt(a)}–{b.astimezone(timezone.utc):%H}:00"
    return f"{_fmt(a)} → {_fmt(b)}"


def summarize_hours(hours: Iterable[datetime], max_ranges: int = 12) -> str:
    """'285 saat, 95 gün, 2026-08-11 11:00 → 2026-11-13 13:00 UTC, 95 aralık: …' biçiminde özet."""
    ordered = sorted(set(hours))
    if not ordered:
        return "0 saat"
    ranges = hour_ranges(ordered)
    days = len({h.astimezone(timezone.utc).date() for h in ordered})
    head = f"{len(ordered)} saat, {days} gün, {_fmt(ordered[0])} → {_fmt(ordered[-1])} UTC, {len(ranges)} aralık"
    if max_ranges <= 0:
        return head
    shown = ", ".join(_range_text(a, b) for a, b in ranges[:max_ranges])
    more = f" … (+{len(ranges) - max_ranges})" if len(ranges) > max_ranges else ""
    return f"{head}: {shown}{more}"


@dataclass
class RecoveryReport:
    dry_run: bool
    candidates: list[datetime] = field(default_factory=list)
    local_files: int = 0
    actions: dict[str, list[datetime]] = field(default_factory=lambda: defaultdict(list))
    local_fixes: dict[str, list[datetime]] = field(default_factory=lambda: defaultdict(list))
    recovered: list[datetime] = field(default_factory=list)
    reshaed: list[datetime] = field(default_factory=list)
    quarantined: list[datetime] = field(default_factory=list)
    marked_lost: list[datetime] = field(default_factory=list)
    lost_rows: int = 0
    failed: list[tuple[datetime, str]] = field(default_factory=list)
    deferred: int = 0
    listing_errors: list[str] = field(default_factory=list)
    batch_limit: int = 0
    # B2 kota/yetki hatası: tur durdu, kalanlar sonraki tura (quota | auth)
    stopped: str | None = None

    def count(self, action: str) -> int:
        return len(self.actions.get(action, []))

    def lines(self) -> list[str]:
        if not self.candidates:
            return ["Kurtarma adayı yok (DB'de verisi kalmamış bitmemiş saat yok)."]
        resha = self.local_fixes.get(RESHA, [])
        quarantine = self.local_fixes.get(QUARANTINE, [])
        mismatched = len(resha) + len(quarantine)
        out = [
            f"Kurtarma adayı (bitmemiş, DB'de verisi yok): {summarize_hours(self.candidates, max_ranges=0)}",
            f"Yerel dosyası olan: {self.local_files} · sha256 tutan: {self.local_files - mismatched} "
            f"· tutmayan: {mismatched}",
            "sha256 tutmayan, okunabilen ve satır sayısı tutan (sha256 yenilenip yüklenecek): "
            f"{len(resha)}" + (f" — {summarize_hours(resha, max_ranges=6)}" if resha else ""),
            f"sha256 tutmayan, okunamayan ya da satır sayısı tutmayan ({QUARANTINE_DIR}/ altına taşınacak, "
            f"B2'de de yoksa lost): {len(quarantine)}"
            + (f" — {summarize_hours(quarantine, max_ranges=6)}" if quarantine else ""),
            f"B2'de aynısı zaten var (yüklemeden verified): {self.count(VERIFY_REMOTE)}",
            f"Yerel kopyadan yüklenecek: {self.count(UPLOAD)}"
            + (f" (tur başına {self.batch_limit})" if self.batch_limit else ""),
            f"Yerel yok, B2'de var (.sha256 ile doğrulanacak): {self.count(REMOTE_ONLY)}",
            f"Kayıp (DB'de ve B2'de yok, geçerli yerel kopya yok → lost): {self.count(LOST)}"
            + (f" — {summarize_hours(self.actions[LOST], max_ranges=4)}" if self.count(LOST) else ""),
        ]
        if self.count(UNKNOWN):
            out.append(f"B2 listelenemediği için karar verilemeyen: {self.count(UNKNOWN)}")
        if self.listing_errors:
            out.append("B2 listeleme hataları: " + "; ".join(self.listing_errors[:3]))
        if not self.dry_run:
            out.append(
                f"Bu tur: kurtarılan {len(self.recovered)}, sha256 yenilenen {len(self.reshaed)}, "
                f"karantinaya taşınan {len(self.quarantined)}, lost işaretlenen {len(self.marked_lost)}, "
                f"başarısız {len(self.failed)}, sonraki tura kalan {self.deferred}"
            )
        if self.stopped:
            out.append(f"Tur B2 {KIND_LABELS.get(self.stopped, self.stopped)} hatasıyla durdu; kalanlar sonraki tura.")
        return out

    def as_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "candidates": len(self.candidates),
            "local_files": self.local_files,
            "actions": {k: len(v) for k, v in self.actions.items()},
            "local_fixes": {k: len(v) for k, v in self.local_fixes.items()},
            "recovered": len(self.recovered),
            "reshaed": len(self.reshaed),
            "quarantined": len(self.quarantined),
            "marked_lost": len(self.marked_lost),
            "failed": len(self.failed),
            "deferred": self.deferred,
            "listing_errors": len(self.listing_errors),
            "stopped": self.stopped,
        }


def _month_dir(settings: Any, hour: datetime) -> str:
    return f"{settings.b2_remote}/{TABLE}/year={hour.year}/month={hour.month:02d}"


def _rel_in_month(hour: datetime) -> str:
    return f"day={hour.day:02d}/hour={hour.hour:02d}/{arc_cfg.parquet_name(TABLE, hour)}"


async def _load_candidates(session_factory: Any, now: datetime, hour_lag: int) -> list[Candidate]:
    before = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=hour_lag) + HOUR
    async with session_factory() as session:
        oldest_data = await arc_state.oldest_data_hour(session, TABLE, before)
        rows = await arc_state.list_unfinished(session, TABLE, before)
        out = []
        for row in rows:
            if oldest_data is not None and row.hour_bucket >= oldest_data and await arc_state.hour_has_rows(
                session, TABLE, row.hour_bucket
            ):
                continue
            out.append(Candidate.from_row(row))
    return out


async def _list_months(settings: Any, hours: Iterable[datetime], report: RecoveryReport) -> dict[tuple[int, int], dict]:
    listings: dict[tuple[int, int], dict] = {}
    for year, month in sorted({(h.year, h.month) for h in hours}):
        remote_dir = _month_dir(settings, datetime(year, month, 1, tzinfo=timezone.utc))
        try:
            listings[(year, month)] = await asyncio.to_thread(list_files, settings, remote_dir)
        except RcloneError as exc:
            report.listing_errors.append(f"{year}-{month:02d}: {exc}")
            logger.warning("kurtarma: %s listelenemedi — %s", remote_dir, exc)
    return listings


@dataclass
class PlanItem:
    candidate: Candidate
    action: str
    remote: RemoteFile | None
    local_fix: str | None = None
    note: str = ""


async def _plan(settings: Any, candidates: list[Candidate], report: RecoveryReport) -> dict[datetime, PlanItem]:
    listings = await _list_months(settings, (c.hour for c in candidates), report)
    plan: dict[datetime, PlanItem] = {}
    for c in candidates:
        path = arc_cfg.local_parquet_path(settings, TABLE, c.hour)
        local_exists = path.exists()
        local_valid = local_exists and await asyncio.to_thread(valid_local_copy, path, c.sha256)
        fix, note = None, ""
        if local_exists and not local_valid:
            fix, note = await asyncio.to_thread(inspect_mismatched, path, c.row_count)
            local_valid = fix == RESHA
            report.local_fixes[fix].append(c.hour)
        listing = listings.get((c.hour.year, c.hour.month))
        remote = listing.get(_rel_in_month(c.hour)) if listing is not None else None
        identical = local_valid and await asyncio.to_thread(remote_matches_local, remote, path)
        action = classify(local_valid, listing is not None, remote, identical)
        report.local_files += local_exists
        report.actions[action].append(c.hour)
        plan[c.hour] = PlanItem(c, action, remote, fix, note)
    return plan


async def _mark_archived(session_factory: Any, settings: Any, hour: datetime) -> None:
    async with session_factory() as session:
        await arc_state.mark_uploaded(session, TABLE, hour, b2_path=arc_cfg.b2_parquet_path(settings, TABLE, hour))
        await arc_state.mark_verified(session, TABLE, hour)
        # DB'de bu saatin verisi yok: cleanup'ın yapacağı iş kalmadı
        await arc_state.mark_cleaned(session, TABLE, hour)
        await session.commit()


async def _record_failure(session_factory: Any, hour: datetime, error: str) -> None:
    async with session_factory() as session:
        await arc_state.mark_failed(session, TABLE, hour, error)
        await session.commit()


async def _quarantine(settings: Any, session_factory: Any, plan: dict[datetime, PlanItem],
                      report: RecoveryReport) -> None:
    for h, item in sorted(plan.items()):
        if item.local_fix != QUARANTINE:
            continue
        try:
            dest = await asyncio.to_thread(quarantine_hour_dir, settings, h)
        except OSError as exc:
            await _record_failure(session_factory, h, f"kurtarma: karantinaya taşınamadı — {exc}")
            report.failed.append((h, str(exc)[:200]))
            del plan[h]
            continue
        item.note += f"; {dest} altına taşındı"
        report.quarantined.append(h)
        logger.warning("kurtarma: %s yerel kopya %s", _fmt(h), item.note)


async def _resha(settings: Any, session_factory: Any, plan: dict[datetime, PlanItem], report: RecoveryReport) -> None:
    for h, item in sorted(plan.items()):
        if item.local_fix != RESHA:
            continue
        path = arc_cfg.local_parquet_path(settings, TABLE, h)
        try:
            # archive_one_hour .sha256 eşini yalnız yoksa yazar; eski hash'li eş yüklenmesin.
            sidecar = await asyncio.to_thread(write_checksum_file, path)
            digest = read_checksum(sidecar.read_text(encoding="utf-8"))
            async with session_factory() as session:
                row = await arc_state.get(session, TABLE, h)
                old = row.sha256
                row.sha256, row.file_size_bytes = digest, path.stat().st_size
                row.error = f"kurtarma: yerel kopya {item.note}; sha256 güncellendi (eski: {old or 'boş'})"
                await session.commit()
        except Exception as exc:
            await _record_failure(session_factory, h, f"kurtarma: sha256 güncellenemedi — {exc}")
            report.failed.append((h, str(exc)[:200]))
            del plan[h]
            continue
        report.reshaed.append(h)
        logger.warning("kurtarma: %s yerel kopya %s; sha256 %s → %s", _fmt(h), item.note, old, digest)


async def _sidecar_matches(settings: Any, c: Candidate, remote: RemoteFile) -> bool:
    if c.file_size_bytes is not None and remote.size != c.file_size_bytes:
        return False
    sidecar = f"{arc_cfg.remote_dir_for(download_remote(settings), TABLE, c.hour)}/" \
              f"{arc_cfg.parquet_name(TABLE, c.hour)}.sha256"
    content = await asyncio.to_thread(cat_file, settings, sidecar, timeout=30)
    return bool(c.sha256) and read_checksum(content.decode("utf-8", "replace")) == c.sha256


async def run_recovery(
    session_factory: Any,
    settings: Any,
    now: datetime,
    *,
    dry_run: bool,
    limit: int | None = None,
    notify_event: NotifyEvent | None = None,
) -> RecoveryReport:
    limit = settings.recovery_hours_per_run if limit is None else limit
    report = RecoveryReport(dry_run=dry_run, batch_limit=limit)
    candidates = await _load_candidates(session_factory, now, settings.hour_lag)
    report.candidates = [c.hour for c in candidates]
    if not candidates:
        return report
    plan = await _plan(settings, candidates, report)
    if dry_run:
        return report

    await _quarantine(settings, session_factory, plan, report)
    lost = [item for _, item in sorted(plan.items()) if item.action == LOST]
    if lost:
        async with session_factory() as session:
            for item in lost:
                where = f"yerel kopya {item.note}" if item.local_fix == QUARANTINE else "yerel kopya yok"
                await arc_state.mark_lost(
                    session, TABLE, item.candidate.hour,
                    f"kurtarma: DB'de veri ve B2'de nesne yok, {where} ({_fmt(now)} UTC)",
                )
            await session.commit()
        report.marked_lost = [item.candidate.hour for item in lost]
        report.lost_rows = sum(item.candidate.row_count or 0 for item in lost)
        if notify_event is not None:
            moved = sum(item.local_fix == QUARANTINE for item in lost)
            quarantine_note = (
                f" {moved} saatin yerel kopyası okunamadı ya da satır sayısı tutmadı; "
                f"{Path(settings.local_dir) / QUARANTINE_DIR} altına taşındı (silinmedi)." if moved else ""
            )
            await notify_event(
                "warning", "Arşivde kalıcı kayıp saatler",
                f"{summarize_hours(report.marked_lost)}. archive_state'e göre ~{report.lost_rows:,} satır."
                f"{quarantine_note} Bu saatler 'lost' olarak işaretlendi; arşivleyici ve izleme artık onları "
                "beklemiyor.",
            )

    await _resha(settings, session_factory, plan, report)
    for h, item in sorted(plan.items()):
        if item.action == VERIFY_REMOTE:
            await _mark_archived(session_factory, settings, h)
            report.recovered.append(h)

    work = [item for _, item in sorted(plan.items()) if item.action in (UPLOAD, REMOTE_ONLY)]
    due = [item for item in work if is_due(item.candidate.hour_state(), now)]
    report.deferred = len(work) - min(len(due), limit)
    started = time.monotonic()
    for i, item in enumerate(due[:limit]):
        h, action, c, remote = item.candidate.hour, item.action, item.candidate, item.remote
        if time.monotonic() - started > BUDGET_SECONDS:
            report.deferred += len(due[:limit]) - i
            logger.warning("kurtarma: %d sn bütçe doldu, kalanlar sonraki tura", BUDGET_SECONDS)
            break
        try:
            if action == UPLOAD:
                async with session_factory() as session:
                    await archive_one_hour(session, settings, h)
                async with session_factory() as session:
                    await arc_state.mark_cleaned(session, TABLE, h)
                    await session.commit()
            else:
                if not await _sidecar_matches(settings, c, remote):
                    raise RuntimeError("B2'deki nesnenin boyutu/.sha256'sı archive_state ile uyuşmuyor")
                await _mark_archived(session_factory, settings, h)
            report.recovered.append(h)
        except Exception as exc:
            if action != UPLOAD:  # archive_one_hour hatayı kendisi yazar
                await _record_failure(session_factory, h, f"kurtarma: {exc}")
            report.failed.append((h, str(exc)[:200]))
            logger.error("kurtarma: %s başarısız — %s", _fmt(h), exc)
            kind = classify_exception(exc)
            if kind in (QUOTA, AUTH):
                # Kota/yetki saat başına değişmez: kalan saatleri denemek yalnız aynı hatayı tekrarlar.
                report.stopped = kind
                report.deferred += len(due[:limit]) - i - 1
                break
    return report
