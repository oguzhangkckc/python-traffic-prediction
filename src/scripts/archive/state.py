"""archive_state tablosu için async CRUD işlemleri.

Her fonksiyon bir SQLAlchemy async session alır; commit/rollback çağıranın sorumluluğundadır.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.infrastructure.database.models import ArchiveStateDB

logger = logging.getLogger(__name__)

TABLE_SEGMENT_TRAFFIC = "segment_traffic"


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
    session: AsyncSession, table: str, hour_bucket: datetime, error: str
) -> None:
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
        row.retry_count = (row.retry_count or 0) + 1
    row.error = error[:2000]  # sütun sınırı için kırp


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
    """DB'deki en eski arşivlenmemiş saati döner.

    segment_traffic'teki en eski collected_at'i saat'e truncate eder,
    sonra bunu archive_state ile karşılaştırır.
    """
    # Tablo adına göre dinamik sorgu — şimdilik sadece segment_traffic destekleniyor
    result = await session.execute(
        text(
            f"SELECT date_trunc('hour', MIN(collected_at)) "  # noqa: S608
            f"FROM {table} WHERE collected_at < :cutoff"
        ),
        {"cutoff": cutoff},
    )
    oldest_in_db = result.scalar_one_or_none()
    if oldest_in_db is None:
        return None

    # Bu saat zaten verified/cleaned mi?
    state = await get(session, table, oldest_in_db)
    if state and state.status in ("verified", "cleaned"):
        # En eski arşivlenmemiş saati bul (archive_state'e bakarak)
        result2 = await session.execute(
            text(
                f"SELECT date_trunc('hour', collected_at) AS h "  # noqa: S608
                f"FROM {table} "
                f"WHERE collected_at < :cutoff "
                f"GROUP BY h "
                f"ORDER BY h ASC"
            ),
            {"cutoff": cutoff},
        )
        for (hour,) in result2.fetchall():
            s = await get(session, table, hour)
            if s is None or s.status not in ("verified", "cleaned"):
                return hour
        return None

    return oldest_in_db


async def _require(
    session: AsyncSession, table: str, hour_bucket: datetime
) -> ArchiveStateDB:
    row = await get(session, table, hour_bucket)
    if row is None:
        raise RuntimeError(
            f"archive_state kaydı bulunamadı: {table} / {hour_bucket.isoformat()}"
        )
    return row
