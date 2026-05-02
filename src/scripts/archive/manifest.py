"""Saatlik ve günlük manifest oluşturma / B2'ye yükleme."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "1"


def build_hourly_manifest(
    table: str,
    hour_bucket: datetime,
    row_count: int,
    sha256: str,
    file_size_bytes: int,
    parquet_filename: str,
) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "table": table,
        "hour_bucket": hour_bucket.isoformat(),
        "row_count": row_count,
        "file": parquet_filename,
        "sha256": sha256,
        "file_size_bytes": file_size_bytes,
        "created_at": datetime.now(tz=timezone.utc).isoformat(),
    }


async def build_daily_manifest(
    session: AsyncSession,
    table: str,
    target_date: date,
) -> dict:
    """Bir günün 24 saatini archive_state üzerinden kontrol eder."""
    from src.infrastructure.database.models import ArchiveStateDB
    from sqlalchemy import select

    day_start = datetime(
        target_date.year, target_date.month, target_date.day, 0, 0, 0,
        tzinfo=timezone.utc,
    )
    day_end = day_start + timedelta(days=1)

    result = await session.execute(
        select(ArchiveStateDB).where(
            ArchiveStateDB.table_name == table,
            ArchiveStateDB.hour_bucket >= day_start,
            ArchiveStateDB.hour_bucket < day_end,
        ).order_by(ArchiveStateDB.hour_bucket)
    )
    rows = result.scalars().all()

    verified = [r for r in rows if r.status in ("verified", "cleaned")]
    failed = [r for r in rows if r.status == "failed"]
    total_rows = sum(r.row_count or 0 for r in verified)

    # Eksik saatleri hesapla
    present_hours = {r.hour_bucket.hour for r in rows}
    missing_hours = [h for h in range(24) if h not in present_hours]

    status = "complete" if len(verified) == 24 and not missing_hours else "partial"

    if status == "partial":
        logger.error(
            "build_daily_manifest: %s eksik — verified=%d/24, missing=%s, failed=%d",
            target_date.isoformat(),
            len(verified),
            missing_hours,
            len(failed),
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "date": target_date.isoformat(),
        "table": table,
        "hours_complete": len(verified),
        "hours_missing": missing_hours,
        "hours_failed": [r.hour_bucket.hour for r in failed],
        "row_count_total": total_rows,
        "status": status,
        "created_at": datetime.now(tz=timezone.utc).isoformat(),
    }


def write_manifest_json(data: dict, local_path: Path) -> None:
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
