"""
Background task scheduler.
Belirli aralıklarla (örn: her saat başı) veri çekme ve tahmin işlemlerini tetikler.
"""

from __future__ import annotations

import logging
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from config.settings import get_settings
from src.core.entities.models import PredictionHorizon
from src.api.dependencies import (
    get_prediction_service,
    get_traffic_repository,
    get_weather_repository,
    get_prediction_repository,
    get_weather_client,
    get_traffic_model,
)
from src.infrastructure.cache.redis_manager import get_cache_manager
from src.infrastructure.database.connection import AsyncSessionLocal

logger = logging.getLogger(__name__)


class PredictionScheduler:
    """Trafik tahminlerini arka planda çalışan zamanlanmış görevlerle yönetir."""

    def __init__(self) -> None:
        self.scheduler = AsyncIOScheduler()
        self.settings = get_settings()

    def start(self) -> None:
        """Scheduler'ı başlatır ve görevleri programlar."""
        # Cron mantığı: "0 * * * *" -> Her saat başı saat tam 00 dakikasında çalış
        trigger = CronTrigger.from_crontab(self.settings.prediction.schedule_cron)
        
        self.scheduler.add_job(
            self.generate_all_predictions,
            trigger=trigger,
            id="generate_predictions_hourly",
            name="Generate hourly traffic predictions",
            replace_existing=True,
        )
        self.scheduler.start()
        logger.info(f"🚦 Scheduler started. Cron: {self.settings.prediction.schedule_cron}")

    def stop(self) -> None:
        """Scheduler'ı güvenlice durdurur."""
        self.scheduler.shutdown()
        logger.info("🛑 Scheduler stopped.")

    async def generate_all_predictions(self) -> None:
        """Scheduled Job: Tüm aktif lokasyonlar için tüm ufuklarda tahmin üret."""
        logger.info("⏰ Triggering hourly prediction task...")
        
        # AsyncTask içinde kendi bağımlılıklarımızı bir Session oluşturarak sağlamalıyız
        # Çünkü FastAPI dışındayız (Request scope'u yok)
        async with AsyncSessionLocal() as session:
            try:
                # Bağımlılıkları manuel ayağa kaldır (Dependency Injection manuel)
                traffic_repo = await get_traffic_repository(session)
                weather_repo = await get_weather_repository(session)
                prediction_repo = await get_prediction_repository(session)
                weather_client = await get_weather_client()
                model = await get_traffic_model()
                cache = await get_cache_manager()
                
                prediction_service = await get_prediction_service(
                    traffic_repo=traffic_repo,
                    weather_repo=weather_repo,
                    prediction_repo=prediction_repo,
                    weather_client=weather_client,
                    model=model,
                    cache=cache
                )
                
                # DB'deki tüm aktif ölçüm noktalarını bul (FSM, vb.)
                locations = await traffic_repo.get_all_active_locations()
                horizons = self.settings.prediction.horizons # [1, 2, 3, 6, 12, 24]
                
                for loc in locations:
                    logger.info(f"Generating predictions for {loc.name} -> Horizons: {horizons}")
                    try:
                        await prediction_service.generate_predictions_for_location(
                            location_code=loc.code,
                            horizons=horizons
                        )
                    except Exception as e:
                        logger.error(f"Failed generating predictions for {loc.code}: {e}")
                
            except Exception as e:
                logger.error(f"Prediction scheduled task encountered a critical error: {e}")

# Singleton instance
prediction_scheduler_service = PredictionScheduler()
