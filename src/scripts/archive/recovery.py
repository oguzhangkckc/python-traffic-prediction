"""Arşiv kurtarma: DB'de verisi kalmamış ama arşivlenmemiş saatler.

Bitmemiş (pending/exported/uploaded/failed) her saat için, DB'de verisi yoksa:

  yerel parquet var, sha256 archive_state ile tutuyor
      B2'de aynı nesne var (listelemedeki boyut + SHA-1; indirme yok) → yüklemeden verified → cleaned
      yoksa → yükle → doğrula → verified → cleaned       (tur başına ARCHIVE_RECOVERY_HOURS_PER_RUN)
  yerel parquet var ama sha256 tutmuyor              → dokunulmaz, raporlanır (elle karar)
  yerel parquet yok
      B2'de nesne var  → .sha256 eşi indirme remote'undan okunup karşılaştırılır → verified → cleaned
      B2'de nesne yok (listeleme başarılı)           → lost (terminal) + tek mesajlık özet

DB'de verisi duran saatler arşivleyicinin (archive_segment_traffic) işidir.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from src.infrastructure.rclone import RcloneError, RemoteFile, cat_file, download_remote, list_files
from src.scripts.archive import config as arc_cfg
from src.scripts.archive import state as arc_state
from src.scripts.archive.checksum import read_checksum
from src.scripts.archive.pipeline import archive_one_hour, valid_local_copy
from src.scripts.archive.scheduling import HourState, is_due
from src.scripts.archive.uploader import remote_matches_local

logger = logging.getLogger(__name__)

TABLE = "segment_traffic"
HOUR = timedelta(hours=1)
BUDGET_SECONDS = 600

VERIFY_REMOTE = "verify_remote"
UPLOAD = "upload"
LOCAL_MISMATCH = "local_mismatch"
REMOTE_ONLY = "remote_only"
LOST = "lost"
UNKNOWN = "unknown"
MISMATCH_NOTE = "kurtarma: yerel kopyanın sha256'sı archive_state ile uyuşmuyor — elle karar gerekli"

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


def classify(
    local_exists: bool, local_matches: bool, remote_known: bool, remote: RemoteFile | None, remote_identical: bool
) -> str:
    if local_exists:
        if not local_matches:
            return LOCAL_MISMATCH
        return VERIFY_REMOTE if remote_identical else UPLOAD
    if not remote_known:
        return UNKNOWN
    return REMOTE_ONLY if remote is not None else LOST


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
    recovered: list[datetime] = field(default_factory=list)
    marked_lost: list[datetime] = field(default_factory=list)
    lost_rows: int = 0
    failed: list[tuple[datetime, str]] = field(default_factory=list)
    deferred: int = 0
    listing_errors: list[str] = field(default_factory=list)
    batch_limit: int = 0

    def count(self, action: str) -> int:
        return len(self.actions.get(action, []))

    def lines(self) -> list[str]:
        if not self.candidates:
            return ["Kurtarma adayı yok (DB'de verisi kalmamış bitmemiş saat yok)."]
        out = [
            f"Kurtarma adayı (bitmemiş, DB'de verisi yok): {summarize_hours(self.candidates, max_ranges=0)}",
            f"Yerel dosyası olan: {self.local_files} · sha256 tutan: "
            f"{self.count(UPLOAD) + self.count(VERIFY_REMOTE)} · tutmayan: {self.count(LOCAL_MISMATCH)}",
            f"B2'de aynısı zaten var (yüklemeden verified): {self.count(VERIFY_REMOTE)}",
            f"Yerel kopyadan yüklenecek: {self.count(UPLOAD)}"
            + (f" (tur başına {self.batch_limit})" if self.batch_limit else ""),
            f"Yerel yok, B2'de var (.sha256 ile doğrulanacak): {self.count(REMOTE_ONLY)}",
            f"Kayıp (DB, yerel kopya ve B2'de yok → lost): {self.count(LOST)}"
            + (f" — {summarize_hours(self.actions[LOST], max_ranges=4)}" if self.count(LOST) else ""),
        ]
        if self.count(LOCAL_MISMATCH):
            out.append(f"sha256 tutmayan saatler: {summarize_hours(self.actions[LOCAL_MISMATCH], max_ranges=6)}")
        if self.count(UNKNOWN):
            out.append(f"B2 listelenemediği için karar verilemeyen: {self.count(UNKNOWN)}")
        if self.listing_errors:
            out.append("B2 listeleme hataları: " + "; ".join(self.listing_errors[:3]))
        if not self.dry_run:
            out.append(
                f"Bu tur: kurtarılan {len(self.recovered)}, lost işaretlenen {len(self.marked_lost)}, "
                f"başarısız {len(self.failed)}, sonraki tura kalan {self.deferred}"
            )
        return out

    def as_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "candidates": len(self.candidates),
            "local_files": self.local_files,
            "actions": {k: len(v) for k, v in self.actions.items()},
            "recovered": len(self.recovered),
            "marked_lost": len(self.marked_lost),
            "failed": len(self.failed),
            "deferred": self.deferred,
            "listing_errors": len(self.listing_errors),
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


async def _plan(settings: Any, candidates: list[Candidate], report: RecoveryReport) -> dict[datetime, tuple]:
    """Her aday için (eylem, aday, uzak nesne)."""
    listings = await _list_months(settings, (c.hour for c in candidates), report)
    plan: dict[datetime, tuple] = {}
    for c in candidates:
        path = arc_cfg.local_parquet_path(settings, TABLE, c.hour)
        local_exists = path.exists()
        local_matches = local_exists and await asyncio.to_thread(valid_local_copy, path, c.sha256)
        listing = listings.get((c.hour.year, c.hour.month))
        remote = listing.get(_rel_in_month(c.hour)) if listing is not None else None
        identical = local_matches and await asyncio.to_thread(remote_matches_local, remote, path)
        action = classify(local_exists, local_matches, listing is not None, remote, identical)
        report.local_files += local_exists
        report.actions[action].append(c.hour)
        plan[c.hour] = (action, c, remote)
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

    lost = [(c, h) for h, (action, c, _) in plan.items() if action == LOST]
    if lost:
        async with session_factory() as session:
            for _, h in lost:
                await arc_state.mark_lost(
                    session, TABLE, h, f"kurtarma: DB'de veri, yerel kopya ve B2'de nesne yok ({_fmt(now)} UTC)"
                )
            await session.commit()
        report.marked_lost = [h for _, h in lost]
        report.lost_rows = sum(c.row_count or 0 for c, _ in lost)
        if notify_event is not None:
            await notify_event(
                "warning", "Arşivde kalıcı kayıp saatler",
                f"{summarize_hours(report.marked_lost)}. archive_state'e göre ~{report.lost_rows:,} satır. "
                "Bu saatler 'lost' olarak işaretlendi; arşivleyici ve izleme artık onları beklemiyor.",
            )

    async with session_factory() as session:
        for h, (action, _, _) in plan.items():
            if action == LOCAL_MISMATCH:
                row = await arc_state.get(session, TABLE, h)
                if row is not None and row.error != MISMATCH_NOTE:
                    row.error = MISMATCH_NOTE
        await session.commit()

    for h, (action, _, _) in sorted(plan.items()):
        if action == VERIFY_REMOTE:
            await _mark_archived(session_factory, settings, h)
            report.recovered.append(h)

    work = [(h, action, c, remote) for h, (action, c, remote) in sorted(plan.items())
            if action in (UPLOAD, REMOTE_ONLY)]
    due = [w for w in work if is_due(w[2].hour_state(), now)]
    report.deferred = len(work) - min(len(due), limit)
    started = time.monotonic()
    for i, (h, action, c, remote) in enumerate(due[:limit]):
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
    return report
