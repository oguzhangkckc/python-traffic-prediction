"""
Job Manager — tüm ARQ worker job'larının merkezi kayıt defteri.

Kullanım:
  # Tüm job'ları tek process'te çalıştır (tavsiye edilen):
  arq src.services.job_manager.UnifiedWorkerSettings

  # Job listesini terminalde gör:
  python -m src.services.job_manager

Her yeni job şu adımlarla eklenir:
  1. İlgili worker modülünde fonksiyonu yaz.
  2. Aşağıdaki JOB_REGISTRY'e bir JobDefinition satırı ekle.
  3. UnifiedWorkerSettings otomatik olarak dahil eder — başka değişiklik gerekmez.
"""

from __future__ import annotations
import logging
import sys
from dataclasses import dataclass
from typing import Callable, Any
from arq import cron
from arq.connections import RedisSettings
from config.settings import get_settings
# ── Job fonksiyonlarını import et ─────────────────────────────────────────────
from src.services.worker import (
    generate_predictions,
    collect_weather,
    startup as _prediction_startup,
    shutdown as _prediction_shutdown,
)
from src.services.segment_worker import (
    collect_segment_traffic,
    sync_tunnel_segments,
    sync_segment_geometry,
    startup as _segment_startup,
    shutdown as _segment_shutdown,
)
from src.services.archive_worker import (
    archive_segment_traffic,
    cleanup_archived_data,
    write_daily_manifest,
    backup_schema_metadata,
)

_settings = get_settings()
logger = logging.getLogger(__name__)


# ── Job tanımı ────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class JobDefinition:
    name: str
    description: str
    schedule: str          # insan okunabilir zamanlama açıklaması
    fn: Callable[..., Any]
    cron_job: Any          # arq.CronJob instance


# ── Cron job'ları oluştur ─────────────────────────────────────────────────────
def _segment_minutes() -> set[int]:
    interval = _settings.tkm.segment_collect_interval_minutes
    return set(range(0, 60, interval))

JOB_REGISTRY: dict[str, JobDefinition] = {
    "generate_predictions": JobDefinition(
        name="generate_predictions",
        description="Aktif lokasyonlar için çok adımlı trafik hız tahmini üretir (1-24h horizon).",
        schedule="Her saat başı (:00)",
        fn=generate_predictions,
        cron_job=cron(
            generate_predictions,
            hour=set(range(24)),
            minute=0,
        ),
    ),
    "collect_weather": JobDefinition(
        name="collect_weather",
        description="Open-Meteo'dan 24 saatlik hava durumu tahminini günceller.",
        schedule="Günde 4 kez (00:30, 06:30, 12:30, 18:30)",
        fn=collect_weather,
        cron_job=cron(collect_weather, hour={0, 6, 12, 18}, minute=30),
    ),
    "collect_segment_traffic": JobDefinition(
        name="collect_segment_traffic",
        description="TKM API'den tüm İstanbul yol segmentlerinin anlık hız/yoğunluk verisini çeker.",
        schedule=f"Her {_settings.tkm.segment_collect_interval_minutes} dakikada bir",
        fn=collect_segment_traffic,
        cron_job=cron(collect_segment_traffic, minute=_segment_minutes()),
    ),
    "sync_tunnel_segments": JobDefinition(
        name="sync_tunnel_segments",
        description="TKM API'den tünel segment ID listesini çeker; yeni ID'leri DB'ye ekler.",
        schedule=f"Günlük {_settings.tkm.tunnel_sync_hour:02d}:00 + worker başlangıcında",
        fn=sync_tunnel_segments,
        cron_job=cron(sync_tunnel_segments, hour=_settings.tkm.tunnel_sync_hour, minute=0),
    ),
    "sync_segment_geometry": JobDefinition(
        name="sync_segment_geometry",
        description="TKM API'den tüm segment geometrilerini (koordinat) çekip DB'ye upsert eder.",
        schedule="Haftalık Pazartesi 04:00",
        fn=sync_segment_geometry,
        cron_job=cron(sync_segment_geometry, weekday=0, hour=4, minute=0),
    ),
    # ── Archive job'ları ──────────────────────────────────────────────────────
    "archive_segment_traffic": JobDefinition(
        name="archive_segment_traffic",
        description="Saatlik segment_traffic verisini Parquet olarak B2'ye arşivler (catch-up dahil).",
        schedule="Her saat :10",
        fn=archive_segment_traffic,
        cron_job=cron(archive_segment_traffic, minute=10),
    ),
    "cleanup_archived_data": JobDefinition(
        name="cleanup_archived_data",
        description="B2'ye arşivlenmiş (verified) ve retention süresi dolmuş saatleri DB'den temizler.",
        schedule="Her saat :30",
        fn=cleanup_archived_data,
        cron_job=cron(cleanup_archived_data, minute=30),
    ),
    "write_daily_manifest": JobDefinition(
        name="write_daily_manifest",
        description="Dünün 24 saatlik arşiv özet manifestini oluşturur ve B2'ye yükler.",
        schedule="Her gece 00:20",
        fn=write_daily_manifest,
        cron_job=cron(write_daily_manifest, hour=0, minute=20),
    ),
    "backup_schema_metadata": JobDefinition(
        name="backup_schema_metadata",
        description="Haftalık DB şeması ve küçük tabloların Parquet snapshot'ını B2'ye yükler.",
        schedule="Haftalık Pazar 03:00",
        fn=backup_schema_metadata,
        cron_job=cron(backup_schema_metadata, weekday=6, hour=3, minute=0),
    ),
}

# ── Birleşik startup / shutdown ───────────────────────────────────────────────
async def _unified_startup(ctx: dict) -> None:
    from src.infrastructure.logging.setup import setup_logging
    setup_logging()
    try:
        await _prediction_startup(ctx)
        await _segment_startup(ctx)
    except Exception:
        logger.exception("Unified worker startup failed; continuing without startup tasks")

async def _unified_shutdown(ctx: dict) -> None:
    try:
        await _prediction_shutdown(ctx)
    except Exception:
        logger.exception("Prediction worker shutdown failed")
    try:
        await _segment_shutdown(ctx)
    except Exception:
        logger.exception("Segment worker shutdown failed")

# ── ARQ UnifiedWorkerSettings ─────────────────────────────────────────────────
class UnifiedWorkerSettings:
    """
    Tüm job'ları tek ARQ process'inde çalıştıran birleşik worker.
    Çalıştırma: arq src.services.job_manager.UnifiedWorkerSettings
    """

    functions = [job.fn for job in JOB_REGISTRY.values()]
    cron_jobs = [job.cron_job for job in JOB_REGISTRY.values()]
    on_startup = _unified_startup
    on_shutdown = _unified_shutdown
    # 12 lokasyon × (weather fetch + DB + model) için yeterli süre.
    # ARQ default 300s → 12 lokasyonda zaman zaman timeout'a düşüyor.
    job_timeout = 900  # 15 dakika
    redis_settings = RedisSettings(
        host=_settings.redis.host,
        port=_settings.redis.port,
        database=_settings.redis.db,
        password=_settings.redis.password or None,
    )

# ── CLI: python -m src.services.job_manager ───────────────────────────────────
def _print_jobs() -> None:
    col_w = [22, 55, 40]
    header = f"{'JOB ADI':<{col_w[0]}}  {'AÇIKLAMA':<{col_w[1]}}  {'ZAMANLAMA'}"
    print(header)
    print("-" * (sum(col_w) + 4))
    for job in JOB_REGISTRY.values():
        desc = job.description if len(job.description) <= col_w[1] else job.description[:col_w[1] - 1] + "…"
        print(f"{job.name:<{col_w[0]}}  {desc:<{col_w[1]}}  {job.schedule}")

if __name__ == "__main__":
    _print_jobs()
    sys.exit(0)
