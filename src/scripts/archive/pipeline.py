"""Tek bir saatlik arşivleme pipeline'ı.

Export → Upload → Verify → Manifest → local cleanup

Bu fonksiyon hem ARQ job'ları hem de backfill CLI'ı tarafından çağrılır.
Her hata noktasında archive_state.status='failed' yazar; exception re-raise edilir.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from config.settings import ArchiveSettings
from src.scripts.archive import config as arc_cfg
from src.scripts.archive import state as arc_state
from src.scripts.archive.checksum import sha256_file, write_checksum_file
from src.scripts.archive.exporter import export_segment_traffic
from src.scripts.archive.manifest import (
    build_hourly_manifest,
    write_manifest_json,
)
from src.scripts.archive.uploader import (
    delete_local,
    upload_dir,
    verify_remote_file,
)

logger = logging.getLogger(__name__)

TABLE = "segment_traffic"


async def archive_one_hour(
    session: AsyncSession,
    settings: ArchiveSettings,
    hour_bucket: datetime,
) -> None:
    """Tek bir saatlik segment_traffic verisini B2'ye arşivler.

    Idempotent: status='verified|cleaned' ise hiçbir şey yapmaz.
    """
    hour_bucket = hour_bucket.replace(minute=0, second=0, microsecond=0)
    if hour_bucket.tzinfo is None:
        hour_bucket = hour_bucket.replace(tzinfo=timezone.utc)

    row = await arc_state.get(session, TABLE, hour_bucket)
    if row and row.status in ("verified", "cleaned"):
        logger.info("archive_one_hour: skip — zaten %s: %s", row.status, hour_bucket.isoformat())
        return

    # ── 1. pending ─────────────────────────────────────────────────────────────
    await arc_state.get_or_create_pending(session, TABLE, hour_bucket)
    await session.commit()

    parquet_path = arc_cfg.local_parquet_path(settings, TABLE, hour_bucket)
    b2_dir = arc_cfg.b2_dir_for(settings, TABLE, hour_bucket)
    b2_parquet = arc_cfg.b2_parquet_path(settings, TABLE, hour_bucket)

    try:
        # ── 2. export ──────────────────────────────────────────────────────────
        export_result = await export_segment_traffic(
            session=session,
            hour_bucket=hour_bucket,
            dest_path=parquet_path,
            row_group_size=settings.parquet_row_group,
            compression=settings.parquet_compression,
        )

        checksum_path = write_checksum_file(parquet_path)
        digest = sha256_file(parquet_path)

        await arc_state.mark_exported(
            session, TABLE, hour_bucket,
            row_count=export_result.row_count,
            file_size_bytes=export_result.file_size_bytes,
            sha256=digest,
        )
        await session.commit()

        # ── 3. manifest ────────────────────────────────────────────────────────
        manifest_data = build_hourly_manifest(
            table=TABLE,
            hour_bucket=hour_bucket,
            row_count=export_result.row_count,
            sha256=digest,
            file_size_bytes=export_result.file_size_bytes,
            parquet_filename=parquet_path.name,
        )
        manifest_path = arc_cfg.local_manifest_path(settings, TABLE, hour_bucket)
        write_manifest_json(manifest_data, manifest_path)

        # ── 4. upload (parquet + sha256 + manifest) ────────────────────────────
        await upload_dir(parquet_path.parent, b2_dir, settings)

        await arc_state.mark_uploaded(session, TABLE, hour_bucket, b2_path=b2_parquet)
        await session.commit()

        # ── 5. verify ──────────────────────────────────────────────────────────
        ok = await verify_remote_file(b2_parquet, export_result.file_size_bytes, settings)
        if not ok:
            raise RuntimeError(f"B2 doğrulama başarısız: {b2_parquet}")

        await arc_state.mark_verified(session, TABLE, hour_bucket)
        await session.commit()

        # ── 6. lokal temizlik ──────────────────────────────────────────────────
        delete_local(parquet_path, checksum_path, manifest_path)
        # Klasör boş kaldıysa sil
        try:
            parquet_path.parent.rmdir()
        except OSError:
            pass

        logger.info(
            "archive_one_hour: TAMAM — %s (%d satır, %.1f MB)",
            hour_bucket.isoformat(),
            export_result.row_count,
            export_result.file_size_bytes / 1024 / 1024,
        )

    except Exception as exc:
        await session.rollback()
        async with session.begin():
            await arc_state.mark_failed(session, TABLE, hour_bucket, error=str(exc))
        logger.error(
            "archive_one_hour: HATA — %s — %s",
            hour_bucket.isoformat(),
            exc,
        )
        raise
