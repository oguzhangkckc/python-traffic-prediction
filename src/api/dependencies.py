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
    ITrafficModel,
    ITrafficRepository,
    IWeatherClient,
    IWeatherRepository,
)
from src.data.collectors.weather_collector import OpenMeteoWeatherClient
from src.data.preprocessors.feature_engineer import TrafficFeatureEngineer
from src.data.repositories.prediction_repository import PredictionRepository
from src.data.repositories.traffic_repository import TrafficRepository
from src.data.repositories.weather_repository import WeatherRepository
from src.infrastructure.cache.redis_manager import CacheManager, get_cache_manager
from src.infrastructure.database.connection import get_db
from src.models.model_factory import ModelFactory
from src.services.prediction_service import PredictionService

logger = logging.getLogger(__name__)

# Module-level cache: modeli her request'te yuklemek yerine bir kez yukle
_cached_model: ITrafficModel | None = None
_cached_feature_engineer: TrafficFeatureEngineer | None = None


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


# --- Machine Learning Model ---

async def get_traffic_model() -> ITrafficModel:
    """
    Aktif modeli yukler ve cache'ler.
    ModelFactory uzerinden config'deki default_model'e gore olusturulur.
    """
    global _cached_model
    if _cached_model is not None:
        return _cached_model

    settings = get_settings()
    model_name = settings.prediction.default_model
    model = ModelFactory.create(model_name)

    # Model artifact'ini bul ve yukle
    import glob

    models_dir = Path(settings.app.models_dir)
    pattern = str(models_dir / model_name / f"{model_name}_*")
    candidates = sorted(glob.glob(pattern), reverse=True)

    for candidate in candidates:
        if "_features.joblib" in candidate:
            continue
        try:
            model.load(candidate)
            _cached_model = model
            logger.info(f"Model yuklendi: {candidate}")
            return model
        except Exception as e:
            logger.warning(f"Model yuklenemedi ({candidate}): {e}")

    logger.warning(f"Egitilmis {model_name} modeli bulunamadi. Tahminler icin once egitim yapilmali.")
    return model


async def get_feature_engineer() -> TrafficFeatureEngineer:
    """Feature engineer state'ini yukle ve cache'le."""
    global _cached_feature_engineer
    if _cached_feature_engineer is not None:
        return _cached_feature_engineer

    import glob

    settings = get_settings()
    model_name = settings.prediction.default_model
    models_dir = Path(settings.app.models_dir)

    feature_engineer = TrafficFeatureEngineer()
    fe_candidates = sorted(
        glob.glob(str(models_dir / model_name / "*_features.joblib")), reverse=True
    )
    if fe_candidates:
        try:
            feature_engineer.load_state(fe_candidates[0])
            logger.info(f"Feature engineer state yuklendi: {fe_candidates[0]}")
        except Exception as e:
            logger.warning(f"Feature engineer state yuklenemedi: {e}")

    _cached_feature_engineer = feature_engineer
    return feature_engineer


# --- Services ---

async def get_prediction_service(
    traffic_repo: ITrafficRepository = Depends(get_traffic_repository),
    weather_repo: IWeatherRepository = Depends(get_weather_repository),
    prediction_repo: IPredictionRepository = Depends(get_prediction_repository),
    weather_client: IWeatherClient = Depends(get_weather_client),
    model: ITrafficModel = Depends(get_traffic_model),
    cache: CacheManager = Depends(get_cache_manager),
    feature_engineer: TrafficFeatureEngineer = Depends(get_feature_engineer),
) -> PredictionService:
    """Tahmin senaryolarini yoneten ana orkestrasyon servisi."""
    return PredictionService(
        traffic_repo=traffic_repo,
        weather_repo=weather_repo,
        prediction_repo=prediction_repo,
        weather_client=weather_client,
        model=model,
        cache=cache,
        feature_engineer=feature_engineer,
    )
