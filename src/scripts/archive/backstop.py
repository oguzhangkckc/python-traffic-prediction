"""Koşullu yedek silme (plan 4.1) — 0012'nin koşulsuz native retention'ının yerine.

ARCHIVE_BACKSTOP_DAYS günden eski ve DB'de verisi duran her saat:
  verified/cleaned ya da geçerli yerel kopyası (sha256 archive_state ile tutan) varsa → DB'den silinir
  değilse → silinmez, critical alarm (blocked)
Disk ARCHIVE_EMERGENCY_DISK_PCT'yi aşarsa (acil durum) en eski saatten başlayarak, disk inene dek:
  arşivli ya da yerel kopyalı → silinir; değilse önce yerel parquet'e export edilip silinir;
  export da olmazsa yine silinir, saat 'lost' olur ve critical olarak bildirilir.
Yerel kopyadan silinen doğrulanmamış saatleri sonra recover_archive B2'ye yükler.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text

from src.scripts.archive import config as arc_cfg
from src.scripts.archive import state as arc_state
from src.scripts.archive.checksum import sha256_file, write_checksum_file
from src.scripts.archive.cleanup import drop_chunks_before
from src.scripts.archive.exporter import export_segment_traffic
from src.scripts.archive.pipeline import valid_local_copy

logger = logging.getLogger(__name__)

TABLE = "segment_traffic"
HOUR = timedelta(hours=1)
EMERGENCY_HOURS_PER_RUN = 24


@dataclass
class BackstopReport:
    deleted: list[datetime] = field(default_factory=list)
    blocked: list[datetime] = field(default_factory=list)
    emergency: bool = False
    emergency_exported: list[datetime] = field(default_factory=list)
    emergency_lost: list[datetime] = field(default_factory=list)
    disk_pct: float | None = None
    drop_error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "deleted": len(self.deleted), "blocked": len(self.blocked), "emergency": self.emergency,
            "emergency_exported": len(self.emergency_exported), "emergency_lost": len(self.emergency_lost),
            "disk_pct": self.disk_pct, "drop_error": self.drop_error,
        }


def can_delete(status: str | None, local_valid: bool) -> bool:
    return status in arc_state.ARCHIVED or local_valid


async def data_hours(session: Any, before: datetime) -> list[datetime]:
    """DB'de verisi olan saatler (hour < before), en eski önce."""
    hour = await arc_state.oldest_data_hour(session, TABLE, before)
    out: list[datetime] = []
    while hour is not None and hour < before:
        if await arc_state.hour_has_rows(session, TABLE, hour):
            out.append(hour)
        hour += HOUR
    return out


async def _delete_hour(session: Any, hour: datetime, status: str | None) -> int:
    result = await session.execute(
        text("DELETE FROM segment_traffic WHERE collected_at >= :lo AND collected_at < :hi"),
        {"lo": hour, "hi": hour + HOUR},
    )
    if status == "verified":
        await arc_state.mark_cleaned(session, TABLE, hour)
    return result.rowcount or 0


async def _local_valid(settings: Any, hour: datetime, sha256: str | None) -> bool:
    path = arc_cfg.local_parquet_path(settings, TABLE, hour)
    return await asyncio.to_thread(valid_local_copy, path, sha256)


async def _export_locally(session: Any, settings: Any, hour: datetime) -> None:
    path = arc_cfg.local_parquet_path(settings, TABLE, hour)
    await arc_state.get_or_create_pending(session, TABLE, hour)
    result = await export_segment_traffic(
        session=session, hour_bucket=hour, dest_path=path,
        row_group_size=settings.parquet_row_group, compression=settings.parquet_compression,
    )
    write_checksum_file(path)
    await arc_state.mark_exported(
        session, TABLE, hour, row_count=result.row_count, file_size_bytes=result.file_size_bytes,
        sha256=sha256_file(path),
    )


async def run_backstop(
    session_factory: Any,
    settings: Any,
    now: datetime,
    disk_pct: Callable[[], float | None],
) -> BackstopReport:
    report = BackstopReport(disk_pct=disk_pct())
    boundary = now.replace(minute=0, second=0, microsecond=0) - timedelta(days=settings.backstop_days)

    async with session_factory() as session:
        old_hours = await data_hours(session, boundary)
        states = await arc_state.list_states(session, TABLE, old_hours[0], old_hours[-1]) if old_hours else {}
    for hour in old_hours:
        state = states.get(hour)
        status, sha = (state.status, state.sha256) if state else (None, None)
        if not can_delete(status, await _local_valid(settings, hour, sha)):
            report.blocked.append(hour)
            continue
        async with session_factory() as session:
            await _delete_hour(session, hour, status)
            await session.commit()
        report.deleted.append(hour)

    pct = report.disk_pct
    if pct is None or pct <= settings.emergency_disk_pct:
        return report

    report.emergency = True
    logger.critical("backstop: disk %%%.1f > %%%.0f — acil durum silmesi", pct, settings.emergency_disk_pct)
    async with session_factory() as session:
        candidates = (await data_hours(session, now))[:EMERGENCY_HOURS_PER_RUN]
    for hour in candidates:
        if pct is not None and pct <= settings.emergency_disk_pct:
            break
        async with session_factory() as session:
            state = await arc_state.get(session, TABLE, hour)
            status, sha = (state.status, state.sha256) if state else (None, None)
            if not can_delete(status, await _local_valid(settings, hour, sha)):
                try:
                    await _export_locally(session, settings, hour)
                    await session.commit()
                    report.emergency_exported.append(hour)
                except Exception as exc:
                    await session.rollback()
                    logger.critical("backstop: %s export edilemedi, veri kaybolacak — %s", hour.isoformat(), exc)
                    await arc_state.get_or_create_pending(session, TABLE, hour)
                    await arc_state.mark_lost(session, TABLE, hour, f"disk acil durumu: export edilemeden silindi ({exc})")
                    report.emergency_lost.append(hour)
                status = (await arc_state.get(session, TABLE, hour)).status
            await _delete_hour(session, hour, status)
            await session.commit()
        async with session_factory() as session:
            try:
                await drop_chunks_before(session, TABLE, hour + HOUR)
                await session.commit()
            except Exception as exc:
                await session.rollback()
                logger.warning("backstop: drop_chunks(%s) başarısız — %s", (hour + HOUR).isoformat(), exc)
                report.drop_error = f"{type(exc).__name__}: {exc}"
        report.deleted.append(hour)
        pct = disk_pct()
    gone = set(report.deleted)
    report.blocked = [h for h in report.blocked if h not in gone]
    return report
