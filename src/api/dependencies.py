"""
FastAPI icin Dependency Injection (Bagimlilik Yonetimi).
Tum Repository ve Service'lerin orneklendigi ve route'lara saglandigi yer.
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from config.settings import get_settings
from src.core.interfaces import (
    IPredictionRepository,
    ITrafficRepository,
    IWeatherClient,
    IWeatherRepository,
)
from src.data.collectors.weather_collector import OpenMeteoWeatherClient
from src.data.repositories.prediction_repository import PredictionRepository
from src.data.repositories.traffic_repository import TrafficRepository
from src.data.repositories.weather_repository import WeatherRepository
from src.infrastructure.cache.redis_manager import CacheManager, get_cache_manager
from src.infrastructure.database.connection import get_db
from src.services.prediction_service import PredictionService

logger = logging.getLogger(__name__)


# --- Data Access & Clients ---

async def get_traffic_repository(
    session: AsyncSession = Depends(get_db),
) -> ITrafficRepository:
    return TrafficRepository(session)


async def get_weather_repository(
    session: AsyncSession = Depends(get_db),
) -> IWeatherRepository:
    return WeatherRepository(session)


async def get_prediction_repository(
    session: AsyncSession = Depends(get_db),
) -> IPredictionRepository:
    return PredictionRepository(session)


async def get_weather_client() -> IWeatherClient:
    settings = get_settings()
    return OpenMeteoWeatherClient(timezone=settings.weather.timezone)


# --- Services ---

async def get_prediction_service(
    traffic_repo: ITrafficRepository = Depends(get_traffic_repository),
    weather_repo: IWeatherRepository = Depends(get_weather_repository),
    prediction_repo: IPredictionRepository = Depends(get_prediction_repository),
    weather_client: IWeatherClient = Depends(get_weather_client),
    cache: CacheManager = Depends(get_cache_manager),
) -> PredictionService:
    """Tahmin senaryolarini yoneten ana orkestrasyon servisi.

    Model ve feature_engineer artık per-location lazy load edilir
    (bkz. src/services/model_loader.py). PredictionService default loader'ı kullanır.
    """
    return PredictionService(
        traffic_repo=traffic_repo,
        weather_repo=weather_repo,
        prediction_repo=prediction_repo,
        weather_client=weather_client,
        cache=cache,
    )
