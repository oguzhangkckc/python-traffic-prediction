"""archive_state tablosu için async CRUD işlemleri.

Her fonksiyon bir SQLAlchemy async session alır; commit/rollback çağıranın sorumluluğundadır.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.infrastructure.database.models import ArchiveStateDB

logger = logging.getLogger(__name__)

TABLE_SEGMENT_TRAFFIC = "segment_traffic"
HOUR = timedelta(hours=1)
ARCHIVED = ("verified", "cleaned")
# lost terminaldir: arşivleyici, kurtarma ve monitor onu bitmiş sayar
FINISHED = ("verified", "cleaned", "lost")
UNFINISHED = ("pending", "exported", "uploaded", "failed")


def _now() -> datetime:
    return datetime.now(tz=timezone.utc)


async def get(
    session: AsyncSession, table: str, hour_bucket: datetime
) -> Optional[ArchiveStateDB]:
    result = await session.execute(
        select(ArchiveStateDB).where(
            ArchiveStateDB.table_name == table,
            ArchiveStateDB.hour_bucket == hour_bucket,
        )
    )
    return result.scalar_one_or_none()


async def get_or_create_pending(
    session: AsyncSession, table: str, hour_bucket: datetime
) -> ArchiveStateDB:
    """Kayıt varsa döner, yoksa pending olarak oluşturur."""
    row = await get(session, table, hour_bucket)
    if row is None:
        row = ArchiveStateDB(
            table_name=table,
            hour_bucket=hour_bucket,
            status="pending",
            retry_count=0,
        )
        session.add(row)
        await session.flush()
    return row


async def mark_exported(
    session: AsyncSession,
    table: str,
    hour_bucket: datetime,
    row_count: int,
    file_size_bytes: int,
    sha256: str,
) -> None:
    row = await _require(session, table, hour_bucket)
    row.status = "exported"
    row.row_count = row_count
    row.file_size_bytes = file_size_bytes
    row.sha256 = sha256
    row.exported_at = datetime.now(tz=timezone.utc)
    row.error = None


async def mark_uploaded(
    session: AsyncSession,
    table: str,
    hour_bucket: datetime,
    b2_path: str,
) -> None:
    row = await _require(session, table, hour_bucket)
    row.status = "uploaded"
    row.b2_path = b2_path
    row.uploaded_at = datetime.now(tz=timezone.utc)


async def mark_verified(
    session: AsyncSession, table: str, hour_bucket: datetime
) -> None:
    row = await _require(session, table, hour_bucket)
    row.status = "verified"
    row.verified_at = datetime.now(tz=timezone.utc)


async def mark_cleaned(
    session: AsyncSession, table: str, hour_bucket: datetime
) -> None:
    row = await _require(session, table, hour_bucket)
    row.status = "cleaned"
    row.cleaned_at = datetime.now(tz=timezone.utc)


async def mark_failed(
    session: AsyncSession, table: str, hour_bucket: datetime, error: str, *, count_retry: bool = True
) -> None:
    """count_retry=False: B2 kotası gibi saatin kendisinden kaynaklanmayan hata; geri çekilme ve
    archive_retry alarmı bu denemeyi saymaz."""
    row = await get(session, table, hour_bucket)
    if row is None:
        row = ArchiveStateDB(
            table_name=table,
            hour_bucket=hour_bucket,
            status="failed",
            retry_count=0,
        )
        session.add(row)
    else:
        row.status = "failed"
        if count_retry:
            row.retry_count = (row.retry_count or 0) + 1
    row.error = error[:2000]  # sütun sınırı için kırp
    row.last_attempt_at = _now()


async def mark_attempt(session: AsyncSession, table: str, hour_bucket: datetime) -> None:
    row = await _require(session, table, hour_bucket)
    row.last_attempt_at = _now()


async def mark_lost(session: AsyncSession, table: str, hour_bucket: datetime, reason: str) -> None:
    row = await _require(session, table, hour_bucket)
    row.status = "lost"
    row.error = reason[:2000]
    row.last_attempt_at = _now()


async def list_states(
    session: AsyncSession, table: str, lo: datetime, hi: datetime
) -> dict[datetime, ArchiveStateDB]:
    """lo <= hour_bucket <= hi aralığındaki kayıtlar (saat → satır)."""
    result = await session.execute(
        select(ArchiveStateDB).where(
            ArchiveStateDB.table_name == table,
            ArchiveStateDB.hour_bucket >= lo,
            ArchiveStateDB.hour_bucket <= hi,
        )
    )
    return {r.hour_bucket: r for r in result.scalars().all()}


async def list_unfinished(
    session: AsyncSession, table: str, before: datetime
) -> list[ArchiveStateDB]:
    """Bitmemiş (pending/exported/uploaded/failed) ve hour_bucket < before olan kayıtlar, en eski önce."""
    result = await session.execute(
        select(ArchiveStateDB)
        .where(
            ArchiveStateDB.table_name == table,
            ArchiveStateDB.status.in_(UNFINISHED),
            ArchiveStateDB.hour_bucket < before,
        )
        .order_by(ArchiveStateDB.hour_bucket.asc())
    )
    return list(result.scalars().all())


async def oldest_data_hour(session: AsyncSession, table: str, before: datetime) -> Optional[datetime]:
    """Tablodaki (collected_at < before) en eski verinin saati; bundan eski saatlerde DB'de veri yok."""
    result = await session.execute(
        text(
            f"SELECT date_trunc('hour', MIN(collected_at)) FROM {table} "  # noqa: S608
            f"WHERE collected_at < :before"
        ),
        {"before": before},
    )
    return result.scalar_one_or_none()


async def hour_has_rows(session: AsyncSession, table: str, hour_bucket: datetime) -> bool:
    result = await session.execute(
        text(
            f"SELECT EXISTS (SELECT 1 FROM {table} "  # noqa: S608
            f"WHERE collected_at >= :lo AND collected_at < :hi)"
        ),
        {"lo": hour_bucket, "hi": hour_bucket + HOUR},
    )
    return bool(result.scalar_one())


async def list_verified_unclean(
    session: AsyncSession, table: str, before: datetime
) -> list[datetime]:
    """status='verified' ve hour_bucket < before olan saatleri döner (en eski önce)."""
    result = await session.execute(
        select(ArchiveStateDB.hour_bucket)
        .where(
            ArchiveStateDB.table_name == table,
            ArchiveStateDB.status == "verified",
            ArchiveStateDB.hour_bucket < before,
        )
        .order_by(ArchiveStateDB.hour_bucket.asc())
    )
    return [r[0] for r in result.fetchall()]


async def list_pending_or_failed(
    session: AsyncSession, table: str, before: datetime
) -> list[datetime]:
    """status IN ('pending','failed') ve hour_bucket < before olan saatleri döner (en eski önce)."""
    result = await session.execute(
        select(ArchiveStateDB.hour_bucket)
        .where(
            ArchiveStateDB.table_name == table,
            ArchiveStateDB.status.in_(["pending", "failed"]),
            ArchiveStateDB.hour_bucket < before,
        )
        .order_by(ArchiveStateDB.hour_bucket.asc())
    )
    return [r[0] for r in result.fetchall()]


async def oldest_unarchived_hour(
    session: AsyncSession, table: str, cutoff: datetime
) -> Optional[datetime]:
    """DB'de verisi olan (collected_at < cutoff) ve verified/cleaned olmayan en eski saat.

    Saatleri en eski veriden yürür; yalnız arşivlenmemiş saatlerde EXISTS sorgular (eskiden
    tablonun tamamını GROUP BY ile tarıyordu).
    """
    hour = await oldest_data_hour(session, table, cutoff)
    if hour is None:
        return None
    states = await list_states(session, table, hour, cutoff)
    while hour < cutoff:
        state = states.get(hour)
        if (state is None or state.status not in ARCHIVED) and await hour_has_rows(session, table, hour):
            return hour
        hour += HOUR
    return None


async def _require(
    session: AsyncSession, table: str, hour_bucket: datetime
) -> ArchiveStateDB:
    row = await get(session, table, hour_bucket)
    if row is None:
        raise RuntimeError(
            f"archive_state kaydı bulunamadı: {table} / {hour_bucket.isoformat()}"
        )
    return row
