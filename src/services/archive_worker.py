"""Archive ARQ job'ları.

archive_segment_traffic  — her saat :10 — export+upload+verify (catch-up dahil)
cleanup_archived_data    — her saat :30 — verified saatleri DB'den temizle
write_daily_manifest     — her gece 00:20 — günlük özet manifest
backup_schema_metadata   — her pazar 03:00 — DB şeması + küçük tablolar

Tüm job'lar job_manager.py'de kayıtlıdır.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

TABLE = "segment_traffic"

# Catch-up döngüsü için graceful wall-clock bütçesi (saniye).
# ARQ job_timeout=900s; tek bir takılı saat 3×300s upload retry ile tüm bütçeyi
# yiyip job'u mid-transaction HARD-KILL ettiriyordu (CancelledError → tutarsız state).
# Bu yumuşak sınır, job_timeout'tan önce temiz çıkmayı garanti eder; kalan saatler
# bir sonraki cron run'da işlenir.
_CATCHUP_BUDGET_SECONDS = 600


async def archive_segment_traffic(ctx: dict) -> bool | None:
    """Bir önceki saati arşivler; geride kalmış saatler varsa en eskiden yakalar.

    Bu turda denenen saatlerin hepsi başarısızsa False döner (kısmi başarı True).
    """
    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.scripts.archive import state as arc_state
    from src.scripts.archive.pipeline import archive_one_hour

    settings = get_settings()
    if not settings.archive.enabled:
        logger.info("archive_segment_traffic: ARCHIVE_ENABLED=false, atlandı")
        return None

    now = datetime.now(tz=timezone.utc)
    cutoff = (now - timedelta(hours=settings.archive.hour_lag)).replace(
        minute=0, second=0, microsecond=0
    )

    async with AsyncSessionLocal() as session:
        # Catch-up: en eski işlenmemiş saati bul
        oldest = await arc_state.oldest_unarchived_hour(session, TABLE, cutoff)

    if oldest is None:
        # Backlog yok, sadece bir önceki saati işle
        hours_to_process = [cutoff]
    else:
        # En eskiden başlayarak max MAX_CATCHUP_HOURS kadar topla
        hours_to_process = []
        cursor = oldest
        while cursor <= cutoff and len(hours_to_process) < settings.archive.max_catchup_hours:
            hours_to_process.append(cursor)
            cursor += timedelta(hours=1)

    if len(hours_to_process) > 1:
        logger.info(
            "archive_segment_traffic: catch-up modu — %d saat işlenecek (%s → %s)",
            len(hours_to_process),
            hours_to_process[0].isoformat(),
            hours_to_process[-1].isoformat(),
        )

    loop = asyncio.get_event_loop()
    started = loop.time()
    attempted = failed = 0
    for hour in hours_to_process:
        # Graceful bütçe: job_timeout'a (900s) çarpıp hard-kill olmadan temiz çık.
        elapsed = loop.time() - started
        if elapsed > _CATCHUP_BUDGET_SECONDS:
            logger.warning(
                "archive_segment_traffic: %.0fs bütçe doldu — kalan saatler "
                "sonraki run'a bırakıldı (%s'den itibaren)",
                elapsed,
                hour.isoformat(),
            )
            break
        attempted += 1
        try:
            async with AsyncSessionLocal() as session:
                await archive_one_hour(session, settings.archive, hour)
        except Exception as exc:
            failed += 1
            logger.error(
                "archive_segment_traffic: %s işlenemedi — %s — sonraki run'a bırakıldı",
                hour.isoformat(),
                exc,
            )
            # Bu saat mark_failed ile işaretlendi; diğer saatlere devam et
            continue

        # DB ve B2'ye nefes ver
        await asyncio.sleep(0.5)

    return not (attempted and failed == attempted)


async def cleanup_archived_data(ctx: dict) -> bool | None:
    """status='verified' olan ve retention süresi dolmuş saatleri DB'den temizler.

    Temizlenemeyen saat kalırsa False döner.

    Önce drop_chunks ile toplu fiziksel silme dener (anında disk alanı açar).
    Arşivlenmemiş saatlerden oluşan boşluklar varsa o saatler için satır DELETE'e
    düşülür — böylece yarım arşivlenmiş veri asla kaybolmaz.
    """
    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.scripts.archive import state as arc_state
    from src.scripts.archive.cleanup import delete_archived_rows, drop_chunks_before

    settings = get_settings()
    if not settings.archive.enabled:
        return

    now = datetime.now(tz=timezone.utc)
    before = now - timedelta(hours=settings.archive.retention_hours)

    async with AsyncSessionLocal() as session:
        hours = await arc_state.list_verified_unclean(session, TABLE, before)
        # drop_chunks için güvenli üst sınır: tablodaki en eski arşivlenmemiş saat.
        # Bu saatten önce biten tüm chunk'lar güvenle kaldırılabilir.
        safe_boundary = await arc_state.oldest_unarchived_hour(session, TABLE, before)

    if not hours:
        return

    logger.info("cleanup_archived_data: %d saat temizlenecek", len(hours))

    # safe_boundary: arşivlenmemiş ilk saat → ondan önceki chunk'lar güvenli
    # safe_boundary=None → tüm veriler arşivlenmiş, hepsi drop edilebilir
    if safe_boundary is not None:
        drop_hours = [h for h in hours if h < safe_boundary]
        fallback_hours = [h for h in hours if h >= safe_boundary]
    else:
        drop_hours = hours
        fallback_hours = []

    # ── Toplu drop_chunks (TimescaleDB chunk fiziksel silme) ─────────────────
    if drop_hours:
        older_than = max(drop_hours) + timedelta(hours=1)
        try:
            async with AsyncSessionLocal() as session:
                n_chunks = await drop_chunks_before(session, TABLE, older_than)
                for hour in drop_hours:
                    await arc_state.mark_cleaned(session, TABLE, hour)
                await session.commit()
            logger.info(
                "cleanup_archived_data: drop_chunks — %d chunk kaldırıldı "
                "(older_than=%s, %d saat)",
                n_chunks,
                older_than.isoformat(),
                len(drop_hours),
            )
        except Exception as exc:
            logger.error(
                "cleanup_archived_data: drop_chunks başarısız (%s) — "
                "satır DELETE'e geçiliyor",
                exc,
            )
            # drop_chunks hatası durumunda tüm saatler için satır DELETE yap
            fallback_hours = hours

    # ── Fallback: satır DELETE (arşiv boşluğu veya drop_chunks hatası) ───────
    failed = 0
    for hour in fallback_hours:
        try:
            async with AsyncSessionLocal() as session:
                deleted = await delete_archived_rows(session, TABLE, hour)
                await session.commit()
            logger.info(
                "cleanup_archived_data: %s — %d satır silindi (row-delete)",
                hour.isoformat(),
                deleted,
            )
        except Exception as exc:
            failed += 1
            logger.error(
                "cleanup_archived_data: %s temizlenemedi — %s", hour.isoformat(), exc
            )
    return failed == 0


async def write_daily_manifest(ctx: dict) -> None:
    """Dünün 24 saatlik özet manifest dosyasını oluşturur ve B2'ye yükler."""
    import tempfile
    from pathlib import Path

    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.scripts.archive.manifest import build_daily_manifest, write_manifest_json
    from src.scripts.archive.uploader import upload_file
    from src.scripts.archive import config as arc_cfg

    settings = get_settings()
    if not settings.archive.enabled:
        return

    yesterday = (datetime.now(tz=timezone.utc) - timedelta(days=1)).date()

    async with AsyncSessionLocal() as session:
        manifest_data = await build_daily_manifest(session, TABLE, yesterday)

    date_str = yesterday.isoformat()
    with tempfile.TemporaryDirectory() as tmp:
        local_path = Path(tmp) / f"{date_str}.json"
        write_manifest_json(manifest_data, local_path)

        b2_dir = arc_cfg.b2_daily_manifest_path(settings.archive, date_str).rsplit("/", 1)[0]
        await upload_file(local_path, b2_dir, settings.archive)

    status = manifest_data["status"]
    logger.info("write_daily_manifest: %s — %s", date_str, status)
    if status == "partial":
        logger.error(
            "write_daily_manifest: EKSIK SAATLER var (%s): %s",
            date_str,
            manifest_data.get("hours_missing"),
        )


async def backup_schema_metadata(ctx: dict) -> bool | None:
    """Haftalık: DB şeması + küçük tabloların Parquet snapshot'ını B2'ye yükler.

    Herhangi bir adım başarısızsa False döner (diğer adımlar yine de denenir).
    """
    import subprocess
    import tempfile
    from pathlib import Path

    from config.settings import get_settings
    from src.scripts.archive.uploader import upload_file

    settings = get_settings()
    if not settings.archive.enabled:
        return

    today = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
    schema_ok = True

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        db = settings.db

        # ── DB şeması ──────────────────────────────────────────────────────────
        schema_file = tmp_path / f"schema_{today}.sql"
        try:
            subprocess.run(
                [
                    "pg_dump",
                    f"--host={db.host}",
                    f"--port={db.port}",
                    f"--username={db.user}",
                    f"--dbname={db.name}",
                    "--schema-only",
                    "--no-owner",
                    "--no-acl",
                    f"--file={schema_file}",
                ],
                capture_output=True,
                text=True,
                timeout=120,
                env={"PGPASSWORD": db.password},
                check=True,
            )
            b2_schema_dir = f"{settings.archive.b2_remote}/schema"
            await upload_file(schema_file, b2_schema_dir, settings.archive)
            logger.info("backup_schema_metadata: şema yüklendi → %s/schema/%s.sql", settings.archive.b2_remote, today)
        except Exception as exc:
            schema_ok = False
            logger.error("backup_schema_metadata: şema dump hatası: %s", exc)

        # ── Küçük tablolar ─────────────────────────────────────────────────────
        tables_ok = await _export_small_tables(tmp_path, today, settings)

    return schema_ok and tables_ok


async def _export_small_tables(tmp_path, today: str, settings) -> bool:
    """traffic_locations, tunnel_segments, model_registry → Parquet + B2 upload.

    Hepsi başarılıysa True.
    """
    import pyarrow as pa
    import pyarrow.parquet as pq
    from sqlalchemy import text
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.scripts.archive.uploader import upload_file

    SMALL_TABLES = ["traffic_locations", "tunnel_segments", "model_registry"]
    year, month, day = today.split("-")
    b2_dir = (
        f"{settings.archive.b2_remote}/metadata"
        f"/year={year}/month={month}/day={day}"
    )

    all_ok = True
    async with AsyncSessionLocal() as session:
        for tbl in SMALL_TABLES:
            try:
                result = await session.execute(text(f"SELECT * FROM {tbl}"))  # noqa: S608
                rows = result.fetchall()
                cols = list(result.keys())
                data = {c: [r[i] for r in rows] for i, c in enumerate(cols)}
                table = pa.table(data)
                path = tmp_path / f"{tbl}.parquet"
                pq.write_table(table, str(path), compression="snappy")
                await upload_file(path, b2_dir, settings.archive)
                logger.info("backup_schema_metadata: %s → %d satır", tbl, len(rows))
            except Exception as exc:
                all_ok = False
                logger.error("backup_schema_metadata: %s hatası: %s", tbl, exc)
    return all_ok
