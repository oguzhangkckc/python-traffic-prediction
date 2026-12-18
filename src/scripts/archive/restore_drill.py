"""Haftalık geri yükleme tatbikatı (plan 4.4).

archive_state'te verified/cleaned bir saat rastgele seçilir (DB'de kopyası kalmamış, 10 günden eski cleaned
saatler ağırlıklı; kurtarmayla yüklenenler de aday), parquet'i indirme remote'undan (ARCHIVE_DOWNLOAD_REMOTE)
geçici dizine indirilir ve kontrol edilir: sha256 archive_state'tekiyle aynı, pyarrow baştan sona okuyor,
satır sayısı archive_state'tekiyle (boşsa B2'deki manifest.json ile) aynı, beklenen kolonlar var.
Uyuşmazlık → critical. İndirme yolu kapalıysa (devre kesici: kota / yetki / ağ) tatbikat atlanır ve ertesi
gün yeniden denenir; 3 gün üst üste atlanırsa warning.

    python -m src.scripts.archive.restore_drill [--hour 2026-12-10T11:00] [--dry-run]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import random
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.infrastructure.rclone import (
    FILE_DOWNLOAD_TIMEOUT_SECONDS,
    KIND_LABELS,
    NOT_FOUND,
    cat_file,
    classify_failure,
    copy_file,
    download_remote,
)
from src.scripts.archive import config as arc_cfg
from src.scripts.archive.state import ARCHIVED

logger = logging.getLogger(__name__)

TABLE = "segment_traffic"
DRILL_WEEKDAY = 6  # Pazar (datetime.weekday)
OLD_AFTER = timedelta(days=10)
OLD_WEIGHT = 4
SKIP_WARN_AFTER = 3
READ_BATCH_ROWS = 65_536

LAST_OK_KEY = "archive:restore_drill:last_ok"
LAST_RESULT_KEY = "archive:restore_drill:last_result"
SKIPS_KEY = "archive:restore_drill:skips"
WATCH_SINCE_KEY = "archive:restore_drill:watch_since"
SKIP_ALERT_KEY = "restore_drill_skipped"
STATE_TTL_SECONDS = 30 * 86_400

OK, MISMATCH, SKIPPED, PLANNED = "ok", "mismatch", "skipped", "planned"


def expected_columns() -> list[str]:
    from src.scripts.archive.exporter import _get_schema

    return list(_get_schema().names)


@dataclass(frozen=True)
class Candidate:
    hour: datetime
    status: str
    sha256: str | None
    row_count: int | None


@dataclass
class DrillResult:
    outcome: str
    candidate: Candidate | None = None
    remote_path: str = ""
    reason: str = ""
    problems: list[str] = field(default_factory=list)
    expected_rows: int | None = None
    rows_source: str = ""
    rows: int | None = None
    size_bytes: int | None = None
    seconds: float | None = None

    def as_dict(self) -> dict[str, Any]:
        c = self.candidate
        return {
            "outcome": self.outcome,
            "hour": c.hour.isoformat() if c else None,
            "status": c.status if c else None,
            "remote_path": self.remote_path,
            "reason": self.reason,
            "problems": self.problems,
            "expected_rows": self.expected_rows,
            "rows_source": self.rows_source,
            "rows": self.rows,
            "size_bytes": self.size_bytes,
            "seconds": self.seconds,
        }

    def line(self) -> str:
        c = self.candidate
        hour = f"{c.hour:%Y-%m-%d %H}:00 UTC ({c.status})" if c else "-"
        if self.outcome == OK:
            return (f"tatbikat başarılı: {hour}, {self.rows} satır ({self.rows_source}), "
                    f"{(self.size_bytes or 0) / 1e6:.1f} MB, {self.seconds:.1f} sn")
        if self.outcome == MISMATCH:
            return f"tatbikat UYUŞMAZLIK: {hour}: " + "; ".join(self.problems)
        if self.outcome == PLANNED:
            return (f"dry-run: {hour} indirilecekti ← {self.remote_path} (sha256 {(c.sha256 or '-')[:12]}…, "
                    f"satır {c.row_count if c.row_count is not None else 'manifest.json'})")
        return f"tatbikat atlandı: {self.reason}"


def is_due(now: datetime, skips: int) -> bool:
    """Pazar günü ya da önceki tur atlandıysa (ertesi gün yeniden dene)."""
    return now.weekday() == DRILL_WEEKDAY or skips > 0


def pick_candidate(candidates: list[Candidate], now: datetime, rng: random.Random) -> Candidate | None:
    if not candidates:
        return None
    weights = [OLD_WEIGHT if c.status == "cleaned" and now - c.hour > OLD_AFTER else 1 for c in candidates]
    return rng.choices(candidates, weights=weights, k=1)[0]


async def load_candidates(session: Any) -> list[Candidate]:
    from sqlalchemy import select

    from src.infrastructure.database.models import ArchiveStateDB as S

    rows = (await session.execute(
        select(S.hour_bucket, S.status, S.sha256, S.row_count)
        .where(S.table_name == TABLE, S.status.in_(ARCHIVED), S.sha256.is_not(None))
    )).all()
    return [Candidate(r[0], r[1], r[2], r[3]) for r in rows]


async def load_hour(session: Any, hour: datetime) -> Candidate | None:
    from src.scripts.archive import state as arc_state

    row = await arc_state.get(session, TABLE, hour)
    if row is None or row.status not in ARCHIVED:
        return None
    return Candidate(row.hour_bucket, row.status, row.sha256, row.row_count)


def inspect_file(
    path: Path, expected_sha256: str | None, expected_rows: int | None, columns: list[str]
) -> tuple[int | None, list[str]]:
    """İndirilen parquet'i baştan sona okur; (satır sayısı, sorunlar)."""
    import pyarrow.parquet as pq

    from src.scripts.archive.checksum import sha256_file

    problems = []
    digest = sha256_file(path)
    if not expected_sha256:
        problems.append("archive_state'te sha256 yok")
    elif digest != expected_sha256:
        problems.append(f"sha256 tutmuyor: indirilen {digest[:12]}…, archive_state {expected_sha256[:12]}…")
    try:
        parquet = pq.ParquetFile(path)
        names = parquet.schema_arrow.names
        rows = sum(batch.num_rows for batch in parquet.iter_batches(batch_size=READ_BATCH_ROWS))
    except Exception as exc:
        problems.append(f"pyarrow okuyamadı: {type(exc).__name__}: {str(exc)[:200]}")
        return None, problems
    missing = [c for c in columns if c not in names]
    if missing:
        problems.append(f"eksik kolonlar: {', '.join(missing)}")
    if expected_rows is None:
        problems.append("beklenen satır sayısı yok (archive_state ve manifest.json boş)")
    elif rows != expected_rows:
        problems.append(f"satır sayısı {rows}, beklenen {expected_rows}")
    return rows, problems


def _manifest_rows(raw: bytes) -> int | None:
    try:
        value = json.loads(raw).get("row_count")
        return int(value) if value is not None else None
    except (ValueError, TypeError, AttributeError):
        return None


def _tmp_parent(tmp_root: str | None) -> str | None:
    if not tmp_root:
        return None
    try:
        Path(tmp_root).mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return tmp_root


async def run_drill(
    session_factory: Any,
    settings: Any,
    now: datetime,
    *,
    hour: datetime | None = None,
    breaker: Any = None,
    rng: random.Random | None = None,
    tmp_root: str | None = None,
    dry_run: bool = False,
) -> DrillResult:
    """settings: ArchiveSettings. breaker verilirse kapalı yolda atlar ve indirme sonucunu ona yazar."""
    if breaker is not None and await breaker.is_open():
        until = await breaker.open_until()
        kind = await breaker.open_reason()
        return DrillResult(SKIPPED, reason=(
            f"B2 indirme yolu {until:%Y-%m-%d %H:%M} UTC'ye kadar kapalı ({KIND_LABELS.get(kind, kind)})"
        ))
    async with session_factory() as session:
        if hour is not None:
            candidate = await load_hour(session, hour)
            if candidate is None:
                raise ValueError(f"{hour.isoformat()} archive_state'te verified/cleaned değil")
        else:
            candidate = pick_candidate(await load_candidates(session), now, rng or random.Random())
    if candidate is None:
        return DrillResult(SKIPPED, reason="archive_state'te verified/cleaned saat yok")

    hour_dir = arc_cfg.remote_dir_for(download_remote(settings), TABLE, candidate.hour)
    result = DrillResult(PLANNED, candidate, remote_path=f"{hour_dir}/{arc_cfg.parquet_name(TABLE, candidate.hour)}")
    if dry_run:
        return result

    with tempfile.TemporaryDirectory(prefix="restore_drill_", dir=_tmp_parent(tmp_root)) as tmp:
        dest = Path(tmp) / arc_cfg.parquet_name(TABLE, candidate.hour)
        started = time.monotonic()
        try:
            await asyncio.to_thread(
                copy_file, settings, result.remote_path, dest, timeout=FILE_DOWNLOAD_TIMEOUT_SECONDS
            )
            result.expected_rows, result.rows_source = candidate.row_count, "archive_state"
            if candidate.row_count is None:
                raw = await asyncio.to_thread(cat_file, settings, f"{hour_dir}/manifest.json", timeout=30)
                result.expected_rows, result.rows_source = _manifest_rows(raw), "manifest.json"
        except Exception as exc:
            kind = await asyncio.to_thread(classify_failure, settings, exc, hour_dir)
            if breaker is not None:
                await breaker.record_failure(str(exc), kind)
            if kind == NOT_FOUND:
                result.outcome = MISMATCH
                result.problems.append(f"B2'de nesne yok: {result.remote_path}")
            else:
                result.outcome = SKIPPED
                result.reason = f"indirme başarısız ({KIND_LABELS.get(kind, kind)}): {str(exc)[:300]}"
            return result
        result.seconds = round(time.monotonic() - started, 1)
        if breaker is not None:
            await breaker.record_success()
        result.size_bytes = dest.stat().st_size
        result.rows, result.problems = await asyncio.to_thread(
            inspect_file, dest, candidate.sha256, result.expected_rows, expected_columns()
        )
    result.outcome = MISMATCH if result.problems else OK
    return result


async def record_outcome(redis: Any, result: DrillResult, now: datetime, alerts: Any = None) -> None:
    """Sonucu Redis'e yazar; alerts verilirse (job) atlamaları sayar ve alarm üretir."""
    from src.infrastructure.notify import Level

    await redis.set(LAST_RESULT_KEY, json.dumps({"at": now.isoformat(), **result.as_dict()}), ex=STATE_TTL_SECONDS)
    if result.outcome == OK:
        await redis.set(LAST_OK_KEY, now.isoformat())
    if alerts is None:
        return
    if result.outcome in (OK, MISMATCH):
        await redis.delete(SKIPS_KEY)
        await alerts.resolve(SKIP_ALERT_KEY)
    if result.outcome == MISMATCH:
        c = result.candidate
        await alerts.notify_event(
            Level.CRITICAL, "Geri yükleme tatbikatı başarısız",
            f"{c.hour:%Y-%m-%d %H}:00 UTC ({c.status}) B2'den indirilen arşiv doğrulanamadı: "
            + "; ".join(result.problems)
            + f". Dosya: {result.remote_path}. Elle yeniden: python -m src.scripts.archive.restore_drill "
              f"--hour {c.hour:%Y-%m-%dT%H:00}",
        )
    elif result.outcome == SKIPPED:
        raw = await redis.get(SKIPS_KEY)
        skips = (int(raw) if raw and str(raw).isdigit() else 0) + 1
        await redis.set(SKIPS_KEY, str(skips), ex=STATE_TTL_SECONDS)
        if skips >= SKIP_WARN_AFTER:
            await alerts.fire(
                SKIP_ALERT_KEY, Level.WARNING, "Geri yükleme tatbikatı yapılamıyor",
                f"Tatbikat {skips} gündür üst üste atlandı. Son neden: {result.reason}",
            )


def _parse_hour(raw: str) -> datetime:
    hour = datetime.fromisoformat(raw)
    if hour.tzinfo is None:
        hour = hour.replace(tzinfo=timezone.utc)
    return hour.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


async def _main(args: argparse.Namespace) -> int:
    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal

    settings = get_settings()
    now = datetime.now(timezone.utc)
    try:
        result = await run_drill(
            AsyncSessionLocal, settings.archive, now, hour=_parse_hour(args.hour) if args.hour else None,
            tmp_root=settings.segment_forecast.tmp_dir, dry_run=args.dry_run,
        )
    except ValueError as exc:
        print(f"hata: {exc}", file=sys.stderr)
        return 2
    print(result.line())
    if result.outcome == OK and result.candidate is not None:
        print(f"  {result.remote_path}")
    if not args.dry_run:
        try:
            from src.infrastructure.cache.redis_manager import get_redis

            await record_outcome(await get_redis(), result, now)
        except Exception as exc:
            print(f"uyarı: sonuç Redis'e yazılamadı ({type(exc).__name__})", file=sys.stderr)
    return {OK: 0, PLANNED: 0, MISMATCH: 1}.get(result.outcome, 2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.scripts.archive.restore_drill",
        description="B2'den bir arşiv saatini indirip doğrular (indirme remote'u; devre kesiciye bakmaz).",
    )
    parser.add_argument("--hour", help="saat (ör. 2026-12-10T11:00; saat dilimsizse UTC); yoksa rastgele")
    parser.add_argument("--dry-run", action="store_true", help="yalnız seçimi göster, indirme")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    return asyncio.run(_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
