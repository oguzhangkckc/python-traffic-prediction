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


async def generate_predictions(ctx: dict) -> bool:
    """Her saat basi tum aktif lokasyonlar icin tahmin uret.

    Tek tek lokasyon hataları loglanır; hiçbir lokasyon başarılı olmazsa False döner.
    """
    from src.data.collectors.weather_collector import OpenMeteoWeatherClient
    from src.data.repositories.model_registry_repository import ModelRegistryRepository
    from src.data.repositories.prediction_repository import PredictionRepository
    from src.data.repositories.traffic_repository import TrafficRepository
    from src.data.repositories.weather_repository import WeatherRepository
    from src.infrastructure.cache.redis_manager import get_cache_manager
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.services.prediction_service import PredictionService

    settings = get_settings()
    weather_client = OpenMeteoWeatherClient(timezone=settings.weather.timezone)
    cache = await get_cache_manager()

    # Aktif lokasyonları ayrı bir session ile çek (sonraki session'lardan izole)
    async with AsyncSessionLocal() as list_session:
        locations = await TrafficRepository(list_session).get_all_active_locations()

    horizons = settings.prediction.horizons
    succeeded = 0

    # Her lokasyon için AYRI session: bir lokasyondaki DB hatası diğerlerini etkilemez.
    for loc in locations:
        async with AsyncSessionLocal() as session:
            try:
                prediction_service = PredictionService(
                    traffic_repo=TrafficRepository(session),
                    weather_repo=WeatherRepository(session),
                    prediction_repo=PredictionRepository(session),
                    weather_client=weather_client,
                    cache=cache,
                    active_model=ModelRegistryRepository(session, settings.prediction.default_model).active,
                )
                await prediction_service.generate_predictions_for_location(
                    location_code=loc.code, horizons=horizons
                )
                await session.commit()
                succeeded += 1
                logger.info(f"Tahminler uretildi: {loc.code}")
            except Exception as e:
                logger.error(f"Tahmin hatasi ({loc.code}): {e}")
                await session.rollback()

    if locations and succeeded == 0:
        logger.error("generate_predictions: %d lokasyonun hiçbiri için tahmin üretilemedi", len(locations))
        return False
    return True


async def collect_weather(ctx: dict) -> bool:
    """Gunde 4 kez hava durumu tahminlerini guncelle (hiçbir lokasyon başarılı olmazsa False)."""
    from src.data.collectors.weather_collector import OpenMeteoWeatherClient
    from src.data.repositories.traffic_repository import TrafficRepository
    from src.data.repositories.weather_repository import WeatherRepository
    from src.infrastructure.database.connection import AsyncSessionLocal

    settings = get_settings()
    weather_client = OpenMeteoWeatherClient(timezone=settings.weather.timezone)

    async with AsyncSessionLocal() as list_session:
        locations = await TrafficRepository(list_session).get_all_active_locations()

    succeeded = 0
    for loc in locations:
        async with AsyncSessionLocal() as session:
            try:
                forecasts = await weather_client.fetch_forecast(
                    lat=loc.lat, lon=loc.lon, hours_ahead=24
                )
                for f in forecasts:
                    f.location_id = loc.id
                await WeatherRepository(session).save_weather_bulk(forecasts)
                await session.commit()
                succeeded += 1
                logger.info(f"Hava durumu guncellendi: {loc.code} ({len(forecasts)} saat)")
            except Exception as e:
                logger.error(f"Hava durumu hatasi ({loc.code}): {e}")
                await session.rollback()

    if locations and succeeded == 0:
        logger.error("collect_weather: %d lokasyonun hiçbiri güncellenemedi", len(locations))
        return False
    return True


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
        password=_settings.redis.password or None,
    )
