"""Tek bir saatlik arşivleme pipeline'ı.

Export (ya da geçerli yerel kopya) → Manifest → Upload → Verify → verified

Bu fonksiyon ARQ job'ları (arşivleyici, kurtarma) ve backfill CLI'ı tarafından çağrılır.
Hata noktalarında archive_state.status='failed' yazılır (retry_count, last_attempt_at); exception
yeniden fırlatılır. Yerel kopya verify sonrası silinmez: ARCHIVE_LOCAL_KEEP_DAYS boyunca backfill
kaynağıdır, local_copies.prune_local_copies siler.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from config.settings import ArchiveSettings
from src.infrastructure.rclone import QUOTA, QUOTA_MESSAGE, classify_exception
from src.scripts.archive import config as arc_cfg
from src.scripts.archive import state as arc_state
from src.scripts.archive.checksum import sha256_file, write_checksum_file
from src.scripts.archive.exporter import export_segment_traffic
from src.scripts.archive.manifest import build_hourly_manifest, write_manifest_json
from src.scripts.archive.uploader import upload_dir, verify_remote_file

logger = logging.getLogger(__name__)

TABLE = "segment_traffic"


class SourceMissingError(RuntimeError):
    """DB'de verisi kalmamış ve geçerli yerel kopyası olmayan saat (önceki export satır içeriyordu)."""


def valid_local_copy(parquet_path: Path, expected_sha256: str | None) -> bool:
    return bool(expected_sha256) and parquet_path.exists() and sha256_file(parquet_path) == expected_sha256


async def archive_one_hour(
    session: AsyncSession,
    settings: ArchiveSettings,
    hour_bucket: datetime,
) -> None:
    """Tek bir saatlik segment_traffic verisini B2'ye arşivler.

    Idempotent: status verified/cleaned/lost ise hiçbir şey yapmaz.
    """
    hour_bucket = hour_bucket.replace(minute=0, second=0, microsecond=0)
    if hour_bucket.tzinfo is None:
        hour_bucket = hour_bucket.replace(tzinfo=timezone.utc)

    row = await arc_state.get(session, TABLE, hour_bucket)
    if row and row.status in arc_state.FINISHED:
        logger.info("archive_one_hour: skip — zaten %s: %s", row.status, hour_bucket.isoformat())
        return

    row = await arc_state.get_or_create_pending(session, TABLE, hour_bucket)
    await arc_state.mark_attempt(session, TABLE, hour_bucket)
    prior_sha, prior_rows = row.sha256, row.row_count or 0
    await session.commit()

    parquet_path = arc_cfg.local_parquet_path(settings, TABLE, hour_bucket)
    b2_dir = arc_cfg.b2_dir_for(settings, TABLE, hour_bucket)

    try:
        # Retry önce yerel kopyayı kullanır: DB'deki satırlar o sırada silinmiş olabilir.
        if await asyncio.to_thread(valid_local_copy, parquet_path, prior_sha):
            digest, row_count = prior_sha, prior_rows
            file_size = parquet_path.stat().st_size
            if not parquet_path.with_suffix(".parquet.sha256").exists():
                write_checksum_file(parquet_path)
            logger.info("archive_one_hour: %s yerel kopyadan (DB'den yeniden export yok)", hour_bucket.isoformat())
        else:
            if prior_rows > 0 and not await arc_state.hour_has_rows(session, TABLE, hour_bucket):
                raise SourceMissingError(
                    f"{hour_bucket.isoformat()}: DB'de veri yok, geçerli yerel kopya yok "
                    f"(önceki export {prior_rows} satır) — kurtarma job'una bırakıldı"
                )
            export_result = await export_segment_traffic(
                session=session,
                hour_bucket=hour_bucket,
                dest_path=parquet_path,
                row_group_size=settings.parquet_row_group,
                compression=settings.parquet_compression,
            )
            write_checksum_file(parquet_path)
            digest = sha256_file(parquet_path)
            row_count, file_size = export_result.row_count, export_result.file_size_bytes
            await arc_state.mark_exported(
                session, TABLE, hour_bucket,
                row_count=row_count, file_size_bytes=file_size, sha256=digest,
            )
            await session.commit()

        write_manifest_json(
            build_hourly_manifest(
                table=TABLE, hour_bucket=hour_bucket, row_count=row_count, sha256=digest,
                file_size_bytes=file_size, parquet_filename=parquet_path.name,
            ),
            arc_cfg.local_manifest_path(settings, TABLE, hour_bucket),
        )

        await upload_dir(parquet_path.parent, b2_dir, settings)
        await arc_state.mark_uploaded(
            session, TABLE, hour_bucket, b2_path=arc_cfg.b2_parquet_path(settings, TABLE, hour_bucket)
        )
        await session.commit()

        await verify_remote_file(b2_dir, parquet_path, settings)
        await arc_state.mark_verified(session, TABLE, hour_bucket)
        await session.commit()

        logger.info(
            "archive_one_hour: TAMAM — %s (%d satır, %.1f MB)",
            hour_bucket.isoformat(), row_count, file_size / 1024 / 1024,
        )

    except Exception as exc:
        await session.rollback()
        quota = classify_exception(exc) == QUOTA
        async with session.begin():
            await arc_state.mark_failed(
                session, TABLE, hour_bucket, error=f"{QUOTA_MESSAGE}: {exc}" if quota else str(exc),
                count_retry=not quota,
            )
        logger.error("archive_one_hour: HATA — %s — %s", hour_bucket.isoformat(), exc)
        raise
