"""segment_traffic → Parquet export.

Bellek güvenli: yield_per ile chunk okuma, ParquetWriter ile akış yazma.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# Parquet şeması — segment_traffic tabloyuna karşılık gelir
def _get_schema():
    import pyarrow as pa
    return pa.schema([
        pa.field("collected_at", pa.timestamp("us", tz="UTC")),
        pa.field("segment_id", pa.int32()),
        pa.field("data_date", pa.timestamp("us", tz="UTC")),
        pa.field("speed_kmh", pa.float32()),
        pa.field("congestion_class", pa.int16()),
        pa.field("data_type", pa.string()),
        pa.field("data_time", pa.string()),
    ])


@dataclass
class ExportResult:
    row_count: int
    file_size_bytes: int
    dest_path: Path


async def export_segment_traffic(
    session: AsyncSession,
    hour_bucket: datetime,
    dest_path: Path,
    row_group_size: int = 100_000,
    compression: str = "snappy",
) -> ExportResult:
    """[hour_bucket, hour_bucket+1h) aralığını Parquet dosyasına yazar."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from src.infrastructure.database.models import SegmentTrafficDB

    hour_end = hour_bucket + timedelta(hours=1)

    stmt = (
        select(SegmentTrafficDB)
        .where(
            SegmentTrafficDB.collected_at >= hour_bucket,
            SegmentTrafficDB.collected_at < hour_end,
        )
        .order_by(SegmentTrafficDB.collected_at, SegmentTrafficDB.segment_id)
    )

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    schema = _get_schema()
    row_count = 0

    with pq.ParquetWriter(str(dest_path), schema, compression=compression) as writer:
        stream = await session.stream_scalars(stmt)
        async for batch_rows in stream.partitions(row_group_size):
            if not batch_rows:
                continue
            batch = pa.record_batch(
                {
                    "collected_at": [
                        r.collected_at.astimezone(timezone.utc).replace(tzinfo=None)
                        if r.collected_at
                        else None
                        for r in batch_rows
                    ],
                    "segment_id": [r.segment_id for r in batch_rows],
                    "data_date": [
                        r.data_date.astimezone(timezone.utc).replace(tzinfo=None)
                        if r.data_date
                        else None
                        for r in batch_rows
                    ],
                    "speed_kmh": [r.speed_kmh for r in batch_rows],
                    "congestion_class": [r.congestion_class for r in batch_rows],
                    "data_type": [r.data_type for r in batch_rows],
                    "data_time": [r.data_time for r in batch_rows],
                },
                schema=schema,
            )
            writer.write_batch(batch)
            row_count += len(batch_rows)

    file_size = dest_path.stat().st_size

    if row_count == 0:
        logger.warning(
            "export_segment_traffic: %s için 0 satır — boş Parquet yazıldı",
            hour_bucket.isoformat(),
        )
    else:
        logger.info(
            "export_segment_traffic: %s → %d satır, %.1f MB",
            hour_bucket.isoformat(),
            row_count,
            file_size / 1024 / 1024,
        )

    return ExportResult(
        row_count=row_count,
        file_size_bytes=file_size,
        dest_path=dest_path,
    )
