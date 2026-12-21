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
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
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
    enforce_retention_backstop,
    recover_archive,
    write_daily_manifest,
    backup_schema_metadata,
    restore_drill,
)
from src.services.calendar_worker import calendar_startup, refresh_calendar_overrides
from src.services.location_worker import (
    backfill_location_measurements,
    enqueue_startup_catchup,
    location_startup_catchup,
    materialize_location_measurements,
    sync_location_segments,
)
from src.services.segment_forecast_worker import (
    aggregate_segment_bins,
    backup_segment_artifact,
    enqueue_segment_forecast_startup,
    evaluate_segment_forecasts,
    export_daily_segment_bins,
    generate_segment_forecasts,
    refresh_segment_profile,
    segment_forecast_startup,
)
from src.services.job_heartbeat import mark_worker_started, with_heartbeat
from src.services.monitor_worker import daily_summary, monitor_system
from src.services.model_worker import compute_forecast_metrics, retrain_location_models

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
    max_silence: timedelta  # son başarıdan bu kadar süre geçerse monitor_system alarm üretir


def _job(
    description: str,
    schedule: str,
    fn: Callable[..., Any],
    max_silence: timedelta,
    **cron_kwargs: Any,
) -> JobDefinition:
    wrapped = with_heartbeat(fn)
    return JobDefinition(
        name=fn.__name__,
        description=description,
        schedule=schedule,
        fn=wrapped,
        cron_job=cron(wrapped, **cron_kwargs),
        max_silence=max_silence,
    )


# ── Cron job'ları oluştur ─────────────────────────────────────────────────────
def _segment_minutes() -> set[int]:
    interval = _settings.tkm.segment_collect_interval_minutes
    return set(range(0, 60, interval))


_DAILY = timedelta(hours=26)
_WEEKLY = timedelta(days=8)

_JOBS = [
    _job(
        "Aktif lokasyonlar için çok adımlı trafik hız tahmini üretir (1-24h horizon).",
        # :05'te yazılan son saatlik ölçümü lag olarak görsün diye :07
        "Her saat :07",
        generate_predictions,
        timedelta(hours=2),
        hour=set(range(24)),
        minute=7,
    ),
    _job(
        "Open-Meteo'dan 24 saatlik hava durumu tahminini günceller.",
        "Günde 4 kez (00:30, 06:30, 12:30, 18:30)",
        collect_weather,
        timedelta(hours=7),
        hour={0, 6, 12, 18},
        minute=30,
    ),
    _job(
        "TKM API'den tüm İstanbul yol segmentlerinin anlık hız/yoğunluk verisini çeker.",
        f"Her {_settings.tkm.segment_collect_interval_minutes} dakikada bir",
        collect_segment_traffic,
        max(timedelta(minutes=10), 2 * timedelta(minutes=_settings.tkm.segment_collect_interval_minutes)),
        minute=_segment_minutes(),
    ),
    _job(
        "TKM API'den tünel segment ID listesini çeker; yeni ID'leri DB'ye ekler.",
        f"Günlük {_settings.tkm.tunnel_sync_hour:02d}:00 + worker başlangıcında",
        sync_tunnel_segments,
        _DAILY,
        hour=_settings.tkm.tunnel_sync_hour,
        minute=0,
    ),
    _job(
        "TKM API'den tüm segment geometrilerini (koordinat) çekip DB'ye upsert eder.",
        "Haftalık Pazartesi 04:00",
        sync_segment_geometry,
        _WEEKLY,
        weekday=0,
        hour=4,
        minute=0,
    ),
    # ── Archive job'ları ──────────────────────────────────────────────────────
    _job(
        "Saatlik segment_traffic verisini Parquet olarak B2'ye arşivler (catch-up dahil).",
        "Her saat :10",
        archive_segment_traffic,
        timedelta(hours=3),
        minute=10,
    ),
    _job(
        "B2'ye arşivlenmiş (verified) ve retention süresi dolmuş saatleri DB'den temizler; yerel kopya süresi.",
        "Her saat :30",
        cleanup_archived_data,
        timedelta(hours=3),
        minute=30,
    ),
    _job(
        "Dünün 24 saatlik arşiv özet manifestini oluşturur ve B2'ye yükler.",
        "Her gece 00:20",
        write_daily_manifest,
        _DAILY,
        hour=0,
        minute=20,
    ),
    _job(
        "Haftalık tablo yedeği (şema + küçük tablolar + tkm_segment ölçümleri) → B2 backups/YYYY-MM-DD/.",
        "Haftalık Pazar 03:00",
        backup_schema_metadata,
        _WEEKLY,
        weekday=6,
        hour=3,
        minute=0,
    ),
    # ── İzleme job'ları ───────────────────────────────────────────────────────
    _job(
        "Veri tazeliği, TKM, job heartbeat, arşiv, disk, sır kontrolleri → alarm + health.",
        "Her 5 dakikada bir (:02, :07, …)",
        monitor_system,
        timedelta(minutes=15),
        minute=set(range(2, 60, 5)),
    ),
    _job(
        "Son 24 saatin özetini (snapshot, arşiv, disk, açık alarmlar) bildirim kanalına gönderir.",
        "Her gün 06:00 UTC (09:00 İstanbul)",
        daily_summary,
        _DAILY,
        hour=6,
        minute=0,
    ),
    # ── Takvim ────────────────────────────────────────────────────────────────
    _job(
        "calendar_overrides tablosunu okuyup process içi takvim cache'ini yeniler.",
        "Her saat :05",
        refresh_calendar_overrides,
        timedelta(hours=3),
        minute=5,
    ),
    # ── Lokasyon ölçümleri (TKM segmentlerinden) ──────────────────────────────
    _job(
        "segment_traffic → segment_traffic_15m: son 2 bin'in 15 dk medyan özeti (upsert).",
        "Her 15 dakikada (:01, :16, :31, :46)",
        aggregate_segment_bins,
        timedelta(minutes=30),
        minute={1, 16, 31, 46},
    ),
    _job(
        "Eşlemeli lokasyonlar için son 2 tam saatin ölçümünü 15 dk bin'lerden üretir.",
        "Her saat :05",
        materialize_location_measurements,
        timedelta(hours=3),
        minute=5,
    ),
    _job(
        "Son 8 günde eksik saatlik ölçümleri 15m → bin deposu → yerel arşiv (≤2 gün) → B2 (≤1 gün) ile tamamlar.",
        "Her saat :25",
        backfill_location_measurements,
        timedelta(hours=3),
        minute=25,
        timeout=1800,
    ),
    _job(
        "Son 20 günde depoda olmayan gün ya da saatleri 15 dk özetlerinden bin deposuna birleştirir (kısaltmaz).",
        "Her gece 00:40",
        export_daily_segment_bins,
        _DAILY,
        hour=0,
        minute=40,
    ),
    # ── Arşiv güvenliği (Faz 4a) ──────────────────────────────────────────────
    _job(
        "Native retention yerine: eski saatleri yalnız verified/yerel kopyalıysa siler + disk acil durumu.",
        "Her saat :40",
        enforce_retention_backstop,
        timedelta(hours=3),
        minute=40,
    ),
    _job(
        "DB'de verisi kalmamış arşivlenmemiş saatleri yerel kopyadan B2'ye yükler; yoksa 'lost' (ilk tur dry-run).",
        "Her saat :50",
        recover_archive,
        timedelta(hours=3),
        minute=50,
    ),
    # ── Lokasyon eşlemesi koruması (Faz 3b, plan 3.3) ─────────────────────────
    _job(
        "Segmenti geometriden düşen/24 sa verisiz lokasyonu ±45°, ≤ 200 m içinde yeniden eşler (warning); "
        "aday yoksa critical. Kapsama < LOCATION_GUARD_MIN_COVERAGE ise atlar; MAX_REMAPS'ten fazla "
        "kırıksa hiçbirini değiştirmez (critical). Kartal/Kumkapı gidiş-dönüş takası şüphesi (24 sa ufku MAE).",
        "Her gün 05:00 (pazartesi 04:00 geometri senkronundan sonra)",
        sync_location_segments,
        _DAILY,
        hour=5,
        minute=0,
    ),
    _job(
        "Geri yükleme tatbikatı: rastgele bir arşiv saatini indirme remote'undan indirip sha256, okuma, "
        "satır sayısı ve kolonları doğrular (uyuşmazlık → critical).",
        "Pazar 04:00 (atlanırsa ertesi gün yeniden)",
        restore_drill,
        _DAILY,
        hour=4,
        minute=0,
    ),
    # ── Lokasyon modelleri (Faz 5) ────────────────────────────────────────────
    _job(
        "Lokasyon modellerini tkm_segment ölçümleriyle yeniden eğitir; son 2 haftada şampiyondan ≥ %2 ve "
        "mevsimsel profilden iyiyse terfi (MODELS_DIR + model_registry), 3 sürüm, B2 yedeği.",
        "Haftalık Pazar 02:00",
        retrain_location_models,
        _WEEKLY,
        weekday=6,
        hour=2,
        minute=0,
        timeout=3600,
    ),
    _job(
        "Dünkü 1/6/24 sa tahminlerini gerçekleşen ölçümle karşılaştırır → location_forecast_metrics; "
        "7 günlük MAE önceki 4 haftadan %25 kötüyse warning.",
        "Her gün 05:15 (günlük özetten önce)",
        compute_forecast_metrics,
        _DAILY,
        hour=5,
        minute=15,
    ),
    # ── Segment tahmini (Faz 6a) ──────────────────────────────────────────────
    _job(
        "Tüm segmentler × 8 ufuk tahmini (model ya da ufkun backtest'te seçilen baseline'ı) → Redis segfc:*; "
        "model artefaktı yoksa sessizce atlar (monitor: segment modeli yok).",
        "Her 15 dakikada (:03, :18, :33, :48; toplamadan 2 dk sonra)",
        generate_segment_forecasts,
        timedelta(minutes=45),
        minute={3, 18, 33, 48},
    ),
    _job(
        "Önceki saatin segment tahminlerini gerçekleşen 15 dk özetleriyle karşılaştırır → "
        "segment_forecast_metrics (saat × ufuk toplu satır, 90 gün).",
        "Her saat :52",
        evaluate_segment_forecasts,
        timedelta(hours=3),
        minute=52,
    ),
    _job(
        "Segment haftalık profilini son 56 günün bin deposuyla yeniler (model yeniden eğitilmez; parça günler hariç).",
        "Pazartesi 02:40 (Pazar 02:00–04:00 kümesinden sonra)",
        refresh_segment_profile,
        _WEEKLY,
        weekday=0,
        hour=2,
        minute=40,
        timeout=1800,
    ),
]

JOB_REGISTRY: dict[str, JobDefinition] = {job.name: job for job in _JOBS}

# ── Birleşik startup / shutdown ───────────────────────────────────────────────
async def _unified_startup(ctx: dict) -> None:
    from src.infrastructure.logging.setup import setup_logging
    setup_logging()
    t0 = time.monotonic()
    await _monitoring_startup()
    await calendar_startup()
    try:
        await _prediction_startup(ctx)
        await _segment_startup(ctx)
    except Exception:
        logger.exception("Unified worker startup failed; continuing without startup tasks")
    await enqueue_startup_catchup(ctx)
    await enqueue_segment_forecast_startup(ctx)
    logger.info("Worker açılışı %.1fs sürdü; cron'lar başlıyor", time.monotonic() - t0)

async def _monitoring_startup() -> None:
    from src.infrastructure.cache.redis_manager import get_redis
    from src.infrastructure.notify import build_notifier

    build_notifier(_settings.notify)  # kanal yoksa uyarı açılışta bir kez loglansın
    try:
        await mark_worker_started(await get_redis(), datetime.now(timezone.utc))
    except Exception as exc:
        logger.warning("worker:started_at yazılamadı: %s", type(exc).__name__)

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

    # Cron olmayan, kuyruğa atılan job'lar: açılış catch-up'ları ve segment artefaktı B2 yedeği
    functions = [job.fn for job in JOB_REGISTRY.values()] + [
        location_startup_catchup, segment_forecast_startup, backup_segment_artifact,
    ]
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
    col_w = [34, 55, 40]
    header = f"{'JOB ADI':<{col_w[0]}}  {'AÇIKLAMA':<{col_w[1]}}  {'ZAMANLAMA'}"
    print(header)
    print("-" * (sum(col_w) + 4))
    for job in JOB_REGISTRY.values():
        desc = job.description if len(job.description) <= col_w[1] else job.description[:col_w[1] - 1] + "…"
        print(f"{job.name:<{col_w[0]}}  {desc:<{col_w[1]}}  {job.schedule}")

if __name__ == "__main__":
    _print_jobs()
    sys.exit(0)
