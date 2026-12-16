"""
Segment trafik veri toplama worker'ı.

Job'lar:
  collect_segment_traffic  — her N dakikada bir TKM API'den anlık segment verisi çeker
  sync_tunnel_segments     — günlük olarak tünel segment ID listesini günceller

Çalıştırma (doğrudan):
  arq src.services.segment_worker.SegmentWorkerSettings

Tavsiye edilen (tüm job'lar birlikte):
  arq src.services.job_manager.UnifiedWorkerSettings
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


async def _record_tkm_metrics(response, collected_at: datetime, saved: bool) -> None:
    from src.infrastructure.cache.redis_manager import get_redis
    from src.services.tkm_metrics import record_collection

    try:
        await record_collection(
            await get_redis(),
            len(response.records),
            response.skipped,
            response.data_date,
            collected_at,
            saved=saved,
        )
    except Exception as e:
        logger.warning("collect_segment_traffic: TKM metrikleri Redis'e yazılamadı: %s", e)


async def collect_segment_traffic(ctx: dict) -> bool:
    """TKM API'den anlık segment trafik verisini çek ve DB'ye kaydet."""
    from src.data.collectors.segment_collector import SegmentCollector
    from src.data.repositories.segment_repository import SegmentRepository
    from src.infrastructure.database.connection import AsyncSessionLocal
    from config.settings import get_settings

    settings = get_settings()

    collector = SegmentCollector(
        base_url=settings.tkm.base_url,
        timeout_seconds=settings.tkm.timeout_seconds,
        max_retries=settings.tkm.max_retries,
    )

    try:
        response = await collector.fetch_segment_data()
    except Exception as e:
        logger.error("collect_segment_traffic: veri çekme hatası: %s", e)
        return False

    collected_at = datetime.now(tz=timezone.utc)
    if not response.records:
        logger.error(
            "collect_segment_traffic: API boş yanıt döndü (%d kayıt atlandı)", response.skipped
        )
        await _record_tkm_metrics(response, collected_at, saved=False)
        return False

    async with AsyncSessionLocal() as session:
        try:
            repo = SegmentRepository(session)
            saved = await repo.save_segment_batch(response, collected_at)
            await session.commit()
            logger.info(
                "collect_segment_traffic: %d kayıt kaydedildi (toplam segment: %d)",
                saved,
                len(response.records),
            )
        except Exception as e:
            await session.rollback()
            logger.error("collect_segment_traffic: DB kayıt hatası: %s", e)
            return False

    await _record_tkm_metrics(response, collected_at, saved=True)
    return True


async def sync_tunnel_segments(ctx: dict) -> bool:
    """TKM API'den tünel segment ID listesini çek; yeni ID'leri DB'ye ekle."""
    from src.data.collectors.segment_collector import SegmentCollector
    from src.data.repositories.segment_repository import SegmentRepository
    from src.infrastructure.database.connection import AsyncSessionLocal
    from config.settings import get_settings

    settings = get_settings()

    collector = SegmentCollector(
        base_url=settings.tkm.base_url,
        timeout_seconds=settings.tkm.timeout_seconds,
        max_retries=settings.tkm.max_retries,
    )

    try:
        segment_ids = await collector.fetch_tunnel_segments()
    except Exception as e:
        logger.error("sync_tunnel_segments: veri çekme hatası: %s", e)
        return False

    async with AsyncSessionLocal() as session:
        try:
            repo = SegmentRepository(session)
            new_count, total = await repo.sync_tunnel_segments(segment_ids)
            await session.commit()
            logger.info(
                "sync_tunnel_segments: %d yeni ID eklendi (toplam gelen: %d)",
                new_count,
                total,
            )
        except Exception as e:
            await session.rollback()
            logger.error("sync_tunnel_segments: DB kayıt hatası: %s", e)
            return False
    return True


async def sync_segment_geometry(ctx: dict) -> bool:
    """TKM API'den tüm segment geometrilerini çekip DB'ye upsert et (haftada bir)."""
    import json
    import httpx
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.infrastructure.database.models import SegmentGeometryDB

    BASE_URL = "https://tkmservices.ibb.gov.tr/web/api/TrafficData/v3/Segments"
    CHUNK_SIZE = 500
    total = 0
    page = 0
    fetch_failed = False

    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            try:
                resp = await client.get(f"{BASE_URL}/{page}")
                resp.raise_for_status()
                data = resp.json()
            except Exception as e:
                logger.error("sync_segment_geometry: sayfa %d çekme hatası: %s", page, e)
                fetch_failed = True
                break

            if not data:
                break

            rows = []
            for item in data:
                try:
                    rows.append({
                        "segment_id": int(item["S"]),
                        "coordinates": json.loads(item["G"]),
                        "district": item.get("Z"),
                    })
                except (KeyError, ValueError):
                    pass

            async with AsyncSessionLocal() as session:
                for i in range(0, len(rows), CHUNK_SIZE):
                    chunk = rows[i:i + CHUNK_SIZE]
                    stmt = (
                        pg_insert(SegmentGeometryDB)
                        .values(chunk)
                        .on_conflict_do_update(
                            index_elements=["segment_id"],
                            set_={
                                "coordinates": pg_insert(SegmentGeometryDB).excluded.coordinates,
                                "district": pg_insert(SegmentGeometryDB).excluded.district,
                                "fetched_at": pg_insert(SegmentGeometryDB).excluded.fetched_at,
                            },
                        )
                    )
                    await session.execute(stmt)
                    total += len(chunk)
                await session.commit()

            logger.info("sync_segment_geometry: sayfa %d — %d segment işlendi", page, len(rows))
            page += 1

    if total:
        await _align_locations_to_segments()

    logger.info("sync_segment_geometry tamamlandı — toplam %d satır", total)
    return not fetch_failed


async def _align_locations_to_segments() -> None:
    """0011 migration'ının hizalaması: taze DB'de geometri henüz yokken no-op
    olduğu için geometri dolduktan sonra burada tekrar çalıştırılır."""
    from sqlalchemy import text
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.infrastructure.database.location_alignment import alignment_statements, bearing_statement

    async with AsyncSessionLocal() as session:
        try:
            for stmt in [*alignment_statements(), bearing_statement()]:
                await session.execute(text(stmt))
            await session.commit()
            logger.info("Lokasyon koordinatları segment orta noktalarına hizalandı")
        except Exception as e:
            await session.rollback()
            logger.error("Lokasyon hizalama hatası: %s", e)


async def _ensure_segment_geometry(ctx: dict) -> None:
    """Geometri tablosu boşsa (DB sıfırlanmış olabilir) haftalık cron'u bekleme."""
    from sqlalchemy import text
    from src.infrastructure.database.connection import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        count = await session.scalar(text("SELECT count(*) FROM segment_geometry"))

    if count:
        return

    logger.warning("segment_geometry boş — geometri senkronu şimdi başlatılıyor")
    await sync_segment_geometry(ctx)


async def startup(ctx: dict) -> None:
    logger.info("Segment Worker başlatılıyor...")
    # Worker ayağa kalktığında tünel listesini hemen senkronize et
    await sync_tunnel_segments(ctx)
    try:
        await _ensure_segment_geometry(ctx)
    except Exception:
        logger.exception("segment_geometry kontrolü başarısız")


async def shutdown(ctx: dict) -> None:
    from src.infrastructure.database.connection import engine
    await engine.dispose()
    logger.info("Segment Worker kapatıldı.")


def _build_cron_jobs():
    """settings'ten interval okuyarak cron job listesi üretir."""
    from arq import cron
    from config.settings import get_settings

    settings = get_settings()
    interval = settings.tkm.segment_collect_interval_minutes
    tunnel_hour = settings.tkm.tunnel_sync_hour

    # 0-59 arası her `interval` dakikada bir çalış
    active_minutes = set(range(0, 60, interval))

    return [
        cron(collect_segment_traffic, minute=active_minutes),
        cron(sync_tunnel_segments, hour=tunnel_hour, minute=0),
    ]


class SegmentWorkerSettings:
    """Sadece segment job'larını çalıştıran standalone ARQ worker."""

    from arq.connections import RedisSettings as _RedisSettings
    from config.settings import get_settings as _get_settings

    _s = _get_settings()

    functions = [collect_segment_traffic, sync_tunnel_segments]
    cron_jobs = _build_cron_jobs()
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = _RedisSettings(
        host=_s.redis.host,
        port=_s.redis.port,
        database=_s.redis.db,
        password=_s.redis.password or None,
    )
