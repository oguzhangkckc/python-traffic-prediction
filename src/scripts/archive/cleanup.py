"""DB'den arşivlenmiş verileri güvenli şekilde silen modül.

Kritik kural: delete_archived_rows yalnızca archive_state.status == 'verified'
olan saatler için çalışır. Diğer durumlarda RuntimeError fırlatır.

drop_chunks_before: TimescaleDB chunk'larını fiziksel olarak kaldırır.
Caller, older_than öncesindeki TÜM saatlerin verified olduğunu garantilemelidir.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.infrastructure.database.models import SegmentTrafficDB
from src.scripts.archive import state as archive_state

logger = logging.getLogger(__name__)


async def delete_archived_rows(
    session: AsyncSession,
    table: str,
    hour_bucket: datetime,
) -> int:
    """Tek bir saatin DB kayıtlarını siler.

    Yalnızca archive_state.status == 'verified' ise çalışır.
    Transaction içinde DELETE + state → 'cleaned' atomik olarak gerçekleşir.
    Silinen satır sayısını döner.
    """
    row = await archive_state.get(session, table, hour_bucket)

    if row is None:
        raise RuntimeError(
            f"delete_archived_rows: archive_state kaydı yok — "
            f"silme iptal ({table} / {hour_bucket.isoformat()})"
        )

    if row.status != "verified":
        raise RuntimeError(
            f"delete_archived_rows: status='{row.status}' — "
            f"yalnızca 'verified' silinebilir ({table} / {hour_bucket.isoformat()})"
        )

    hour_end = hour_bucket + timedelta(hours=1)

    # Tablo adına göre doğru modeli seç
    model = _get_model(table)

    result = await session.execute(
        delete(model).where(
            model.collected_at >= hour_bucket,
            model.collected_at < hour_end,
        )
    )
    deleted = result.rowcount

    await archive_state.mark_cleaned(session, table, hour_bucket)

    logger.info(
        "delete_archived_rows: %s %s → %d satır silindi",
        table,
        hour_bucket.isoformat(),
        deleted,
    )
    return deleted


async def drop_chunks_before(
    session: AsyncSession,
    table: str,
    older_than: datetime,
) -> int:
    """TimescaleDB drop_chunks ile chunk'ları fiziksel olarak kaldırır.

    older_than: Bu zamandan önce BITEN chunk'lar silinir
    (TimescaleDB koşulu: range_end <= older_than).

    Caller, [table_min_time, older_than) aralığındaki tüm saatlerin
    verified olduğunu garantilemelidir — aksi takdirde arşivlenmemiş
    veri geri dönüşü olmadan silinir.

    Silinen chunk sayısını döner.
    """
    # ":ad::tip" bind sayılmaz (SQLAlchemy text() ardından ':' gelen adı atlar), sorguya ham gider: CAST
    result = await session.execute(
        text("SELECT drop_chunks(CAST(:table AS regclass), older_than => CAST(:older_than AS timestamptz))"),
        {"table": table, "older_than": older_than},
    )
    return len(result.fetchall())


def _get_model(table: str):
    if table == "segment_traffic":
        return SegmentTrafficDB
    raise ValueError(f"Desteklenmeyen tablo: {table}")
