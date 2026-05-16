"""
ARQ Worker — Async Redis Queue ile arka plan gorevleri.
APScheduler yerine kullanilir. Ayri bir process olarak calisir.

Calistirma: arq src.services.worker.WorkerSettings
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from arq import cron
from arq.connections import RedisSettings

# Proje kokunu sys.path'e ekle
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from config.settings import get_settings

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


async def generate_predictions(ctx: dict) -> None:
    """Her saat basi tum aktif lokasyonlar icin tahmin uret."""
    from src.data.collectors.weather_collector import OpenMeteoWeatherClient
    from src.data.repositories.prediction_repository import PredictionRepository
    from src.data.repositories.traffic_repository import TrafficRepository
    from src.data.repositories.weather_repository import WeatherRepository
    from src.infrastructure.cache.redis_manager import get_cache_manager
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.services.prediction_service import PredictionService

    settings = get_settings()

    async with AsyncSessionLocal() as session:
        try:
            traffic_repo = TrafficRepository(session)
            weather_repo = WeatherRepository(session)
            prediction_repo = PredictionRepository(session)
            weather_client = OpenMeteoWeatherClient(timezone=settings.weather.timezone)
            cache = await get_cache_manager()

            # PredictionService kendi içinde per-location model loader kullanır
            prediction_service = PredictionService(
                traffic_repo=traffic_repo,
                weather_repo=weather_repo,
                prediction_repo=prediction_repo,
                weather_client=weather_client,
                cache=cache,
            )

            locations = await traffic_repo.get_all_active_locations()
            horizons = settings.prediction.horizons

            for loc in locations:
                try:
                    await prediction_service.generate_predictions_for_location(
                        location_code=loc.code, horizons=horizons
                    )
                    logger.info(f"Tahminler uretildi: {loc.code}")
                except Exception as e:
                    logger.error(f"Tahmin hatasi ({loc.code}): {e}")

            await session.commit()
        except Exception as e:
            logger.error(f"generate_predictions kritik hata: {e}")
            await session.rollback()


async def collect_weather(ctx: dict) -> None:
    """Gunde 4 kez hava durumu tahminlerini guncelle."""
    from src.data.collectors.weather_collector import OpenMeteoWeatherClient
    from src.data.repositories.traffic_repository import TrafficRepository
    from src.data.repositories.weather_repository import WeatherRepository
    from src.infrastructure.database.connection import AsyncSessionLocal

    settings = get_settings()

    async with AsyncSessionLocal() as session:
        try:
            traffic_repo = TrafficRepository(session)
            weather_repo = WeatherRepository(session)
            weather_client = OpenMeteoWeatherClient(timezone=settings.weather.timezone)

            locations = await traffic_repo.get_all_active_locations()

            for loc in locations:
                try:
                    forecasts = await weather_client.fetch_forecast(
                        lat=loc.lat, lon=loc.lon, hours_ahead=24
                    )
                    for f in forecasts:
                        f.location_id = loc.id
                    await weather_repo.save_weather_bulk(forecasts)
                    logger.info(f"Hava durumu guncellendi: {loc.code} ({len(forecasts)} saat)")
                except Exception as e:
                    logger.error(f"Hava durumu hatasi ({loc.code}): {e}")

            await session.commit()
        except Exception as e:
            logger.error(f"collect_weather kritik hata: {e}")
            await session.rollback()


async def startup(ctx: dict) -> None:
    """Worker baslangici."""
    logger.info("ARQ Worker baslatiliyor...")


async def shutdown(ctx: dict) -> None:
    """Worker kapanisi."""
    from src.infrastructure.database.connection import engine
    await engine.dispose()
    logger.info("ARQ Worker kapatildi.")


class WorkerSettings:
    """ARQ worker konfigurasyonu."""

    functions = [generate_predictions, collect_weather]
    cron_jobs = [
        cron(generate_predictions, hour={0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23}, minute=0),
        cron(collect_weather, hour={0, 6, 12, 18}, minute=30),
    ]
    on_startup = startup
    on_shutdown = shutdown

    _settings = get_settings()
    redis_settings = RedisSettings(
        host=_settings.redis.host,
        port=_settings.redis.port,
        database=_settings.redis.db,
    )
