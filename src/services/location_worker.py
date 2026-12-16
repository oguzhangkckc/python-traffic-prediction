"""
Lokasyon ölçümü job'ları: TKM segmentlerinden saatlik traffic_measurements (zamanlamalar job_manager.py'de).

  materialize_location_measurements  her saat :05  son 2 tam saat, 15 dk bin'lerden (upsert)
  backfill_location_measurements     her saat :25  son 8 günün eksik saatleri: 15m → bin deposu → B2
  location_startup_catchup           açılışta kuyruğa atılır (on_startup'ı bloklamaz):
                                     15 dk özet catch-up (≤24 sa) + son 48 saatin ölçümleri
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.services.location_measurements import backfill_missing, floor_hour, materialize_range

logger = logging.getLogger(__name__)

MATERIALIZE_HOURS = 2
STARTUP_MATERIALIZE_HOURS = 48
BACKFILL_DAYS = 8
B2_DAYS_PER_RUN = 1
# Günün son saatinin arşivlenip B2'ye yüklenmesi için pay (archive_segment_traffic her saat :10).
B2_SETTLE = timedelta(hours=2)
B2_TRIED_TTL = timedelta(days=BACKFILL_DAYS + 2)
B2_RETRY_AFTER_ERROR = timedelta(hours=6)
B2_TRIED_KEY = "backfill:b2_tried:{day}"
B2_IN_PROGRESS = "in_progress"
# ARQ'da kayıtlı adı (job_manager.UnifiedWorkerSettings.functions); test eşleşmeyi doğrular
STARTUP_CATCHUP_JOB = "location_startup_catchup"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ingest_day(archive: Any, seg: Any, store: Any, day: date, base: Path) -> dict:
    from src.segment_forecast.ingest import ingest_from_b2

    # Temizlik thread'in içinde: iptal edilen coroutine klasörü thread kullanırken silmesin.
    try:
        return ingest_from_b2(archive, store, day, day, base, seg.bin_minutes, True, seg.duckdb_threads,
                              memory_limit=seg.duckdb_memory_limit)
    finally:
        shutil.rmtree(base, ignore_errors=True)


class ArchiveB2Fetcher:
    """Bir günün ham arşivini B2'den indirip bin deposuna özetler. Her gün en fazla bir kez
    denenir (Redis işareti); hata olursa B2_RETRY_AFTER_ERROR sonra tekrar."""

    def __init__(self, redis: Any, archive_settings: Any, seg_settings: Any, store: Any, now: datetime) -> None:
        self._redis = redis
        self._archive = archive_settings
        self._seg = seg_settings
        self._store = store
        self._now = now

    async def can_fetch(self, day: date) -> bool:
        if not self._archive.enabled or not self._archive.b2_remote:
            return False
        day_end = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(days=1)
        if self._now < day_end + B2_SETTLE:
            return False
        return not await self._redis.exists(B2_TRIED_KEY.format(day=day.isoformat()))

    async def fetch(self, day: date) -> None:
        key = B2_TRIED_KEY.format(day=day.isoformat())
        base = Path(self._seg.tmp_dir) / "segfc_ingest"
        t0 = time.monotonic()
        # Job zaman aşımında iptal edilirse indirme thread'de sürer; işaret, sonraki turların aynı günü
        # paralel başlatmasını (Pi'de iki DuckDB) B2_RETRY_AFTER_ERROR boyunca engeller.
        await self._redis.set(key, B2_IN_PROGRESS, ex=int(B2_RETRY_AFTER_ERROR.total_seconds()))
        try:
            stats = await asyncio.to_thread(_ingest_day, self._archive, self._seg, self._store, day, base)
        except Exception as exc:
            logger.exception("backfill: %s B2'den özetlenemedi", day)
            await self._redis.set(key, f"error:{type(exc).__name__}", ex=int(B2_RETRY_AFTER_ERROR.total_seconds()))
            return
        await self._redis.set(key, json.dumps(stats, default=str), ex=int(B2_TRIED_TTL.total_seconds()))
        if stats.get("days_missing"):
            logger.warning("backfill: B2'de %s için arşiv dosyası yok", day)
        logger.info("backfill: %s B2'den özetlendi (%d bin satırı, eksik saatler %s, %.1fs)",
                    day, stats.get("rows", 0), stats.get("missing_hours", {}).get(day.isoformat(), []),
                    time.monotonic() - t0)


async def materialize_location_measurements(ctx: dict) -> int | bool:
    """Son MATERIALIZE_HOURS tam saati (geç kalan bin'ler için önceki saat de) upsert eder."""
    from src.infrastructure.database.connection import AsyncSessionLocal

    hi = floor_hour(_utcnow())
    lo = hi - timedelta(hours=MATERIALIZE_HOURS)
    try:
        n = await materialize_range(AsyncSessionLocal, lo, hi)
    except Exception:
        logger.exception("materialize_location_measurements başarısız (%s → %s)", lo, hi)
        return False
    logger.info("materialize_location_measurements: %s → %s, %d satır", lo.isoformat(), hi.isoformat(), n)
    return n


async def backfill_location_measurements(ctx: dict) -> dict | bool:
    from config.settings import get_settings
    from src.infrastructure.cache.redis_manager import get_redis
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.segment_forecast.store import BinStore

    settings = get_settings()
    now = _utcnow()
    hi = floor_hour(now)
    lo = hi - timedelta(days=BACKFILL_DAYS)
    store = BinStore(settings.segment_forecast.bins_dir)
    b2 = ArchiveB2Fetcher(await get_redis(), settings.archive, settings.segment_forecast, store, now)
    t0 = time.monotonic()
    try:
        report = await backfill_missing(AsyncSessionLocal, lo, hi, store, b2, B2_DAYS_PER_RUN)
    except Exception:
        logger.exception("backfill_location_measurements başarısız")
        return False
    f = report.filled
    logger.info(
        "backfill_location_measurements: eksik %d → %d (15m %d, depo %d, B2 %d; B2 günü %s), %.1fs",
        report.missing_before, report.missing_after, f["segment_traffic_15m"], f["bin_store"], f["b2"],
        report.b2_days or "-", time.monotonic() - t0,
    )
    return report.as_dict()


async def location_startup_catchup(ctx: dict) -> dict:
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.services.segment_forecast_worker import aggregate_segment_bins_catchup

    t0 = time.monotonic()
    out: dict[str, Any] = {}
    try:
        out["bins"] = await aggregate_segment_bins_catchup()
    except Exception:
        logger.exception("Açılış catch-up: 15 dk özet başarısız")
    out["bins_seconds"] = round(time.monotonic() - t0, 1)
    hi = floor_hour(_utcnow())
    try:
        out["measurements"] = await materialize_range(
            AsyncSessionLocal, hi - timedelta(hours=STARTUP_MATERIALIZE_HOURS), hi
        )
    except Exception:
        logger.exception("Açılış catch-up: lokasyon ölçümleri başarısız")
    out["seconds"] = round(time.monotonic() - t0, 1)
    logger.info("Açılış catch-up bitti: %s", out)
    return out


async def enqueue_startup_catchup(ctx: dict) -> None:
    """ARQ on_startup bitene kadar hiçbir cron çalışmaz; catch-up'ı beklemeden kuyruğa at."""
    redis = ctx.get("redis")
    if redis is None:
        logger.warning("Açılış catch-up kuyruğa atılamadı: ctx['redis'] yok")
        return
    try:
        await redis.enqueue_job(STARTUP_CATCHUP_JOB)
        logger.info("Açılış catch-up kuyruğa atıldı")
    except Exception:
        logger.exception("Açılış catch-up kuyruğa atılamadı")
