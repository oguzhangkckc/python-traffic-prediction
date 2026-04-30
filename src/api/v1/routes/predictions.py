"""
Tahmin endpoint'leri.
Önce Redis cache'e bakar, yoksa DB'den çeker, yoksa PredictionService ile sıfırdan üretir.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from src.api.dependencies import get_prediction_repository, get_prediction_service, get_traffic_repository
from src.core.entities.models import PredictionHorizon
from src.core.exceptions import InsufficientDataError, ModelNotTrainedError
from src.core.interfaces import IPredictionRepository, ITrafficRepository
from src.infrastructure.cache.redis_manager import CacheManager, get_cache_manager
from src.services.prediction_service import PredictionService

router = APIRouter()


class PredictionOut(BaseModel):
    location_code: str
    horizon_hours: int
    target_time: str
    density_index: float
    predicted_count: Optional[int]
    confidence: float
    model_name: str
    cached: bool = False


VALID_HORIZONS = {h.value for h in PredictionHorizon}


def _validate_horizon(horizon: int | None) -> None:
    if horizon is None or horizon in VALID_HORIZONS:
        return

    valid = ", ".join(f"{h}h" for h in sorted(VALID_HORIZONS))
    raise HTTPException(
        status_code=422,
        detail=f"Unsupported prediction horizon '{horizon}h'. Valid options: {valid}.",
    )


@router.get(
    "/predictions/{location_code}",
    response_model=list[PredictionOut],
    summary="Lokasyon için tüm saatlik tahminleri getir",
)
async def get_predictions(
    location_code: str,
    horizon: Optional[int] = Query(
        default=None,
        description="Saat cinsinden tahmin ufku (1,2,3,6,12,24). Boş bırakırsanız hepsi gelir.",
        enum=[1, 2, 3, 6, 12, 24],
    ),
    cache: CacheManager = Depends(get_cache_manager),
    prediction_service: PredictionService = Depends(get_prediction_service),
) -> list[PredictionOut]:
    """
    Belirli bir lokasyon (ör: FSM_AVRUPA) için tahmin sonuçlarını döner.
    Eğer Cache ve DB'de yoksa, taze tahmin oluşturulur (Oluşturma kısmı zaman alabilir).
    """
    _validate_horizon(horizon)
    horizons = [horizon] if horizon else [h.value for h in PredictionHorizon]
    results: list[PredictionOut] = []
    missing_horizons: list[int] = []

    # 1. Önce Cache'den sorgula (en çok 1ms sürecek)
    for h in horizons:
        key = CacheManager.prediction_key(location_code, h)
        cached_data = await cache.get(key)

        if cached_data:
            cached_data["cached"] = True
            results.append(PredictionOut(**cached_data))
        else:
            missing_horizons.append(h)

    # 2. Eğer eksik olanlar varsa Servise gönder ve sıfırdan tahmin üret
    if missing_horizons:
        try:
            fresh_predictions = await prediction_service.generate_predictions_for_location(
                location_code=location_code,
                horizons=missing_horizons,
            )
            
            for fp in fresh_predictions:
                results.append(PredictionOut(
                    location_code=location_code,
                    horizon_hours=fp.horizon_hours.value,
                    target_time=fp.target_time.isoformat(),
                    density_index=fp.density_index,
                    predicted_count=fp.predicted_count,
                    confidence=fp.confidence,
                    model_name=fp.model_name,
                    cached=False,
                ))
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except InsufficientDataError as e:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Prediction unavailable for '{location_code}' because "
                    "this location does not have enough historical traffic data yet."
                ),
            )
        except ModelNotTrainedError as e:
            raise HTTPException(status_code=503, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    # Sonuçları zamana göre sırala (1h, 2h, 3h...)
    return sorted(results, key=lambda x: x.horizon_hours)


@router.get(
    "/predictions/{location_code}/{horizon_hours}h",
    response_model=PredictionOut,
    summary="Sadece belirli bir ufuk için tahmin (Örn: Sadece 6h sonrasını)",
)
async def get_prediction_for_horizon(
    location_code: str,
    horizon_hours: int,
    cache: CacheManager = Depends(get_cache_manager),
    prediction_service: PredictionService = Depends(get_prediction_service),
) -> PredictionOut:
    """Belirli bir zaman dilimi (ör: önümüzdeki 6. saat) için son tahmini hızlıca getir."""
    
    # 1. İstek /predictions/FSM_AVRUPA/ adresine parametre aracılığıyla yönlendir
    predictions = await get_predictions(
        location_code=location_code,
        horizon=horizon_hours,
        cache=cache,
        prediction_service=prediction_service,
    )
    
    if predictions:
        return predictions[0]

    raise HTTPException(
        status_code=404,
        detail=f"No {horizon_hours}h prediction for '{location_code}'.",
    )


_MAX_SPEED = 120.0


class ComparisonPoint(BaseModel):
    time: str
    density: float


class ComparisonOut(BaseModel):
    location_code: str
    actual: list[ComparisonPoint]
    predicted: list[ComparisonPoint]


@router.get(
    "/predictions/{location_code}/comparison",
    response_model=ComparisonOut,
    summary="Son 24 saatlik gerçek yoğunluk vs tahmin karşılaştırması",
)
async def get_comparison(
    location_code: str,
    traffic_repo: ITrafficRepository = Depends(get_traffic_repository),
    prediction_repo: IPredictionRepository = Depends(get_prediction_repository),
) -> ComparisonOut:
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=24)

    location = await traffic_repo.get_location_by_code(location_code)
    if not location or not location.id:
        raise HTTPException(status_code=404, detail=f"Location '{location_code}' not found.")

    measurements, predictions = await asyncio.gather(
        traffic_repo.get_measurements(location.id, start, now),
        prediction_repo.get_predictions_for_time_range(location.id, start, now),
    )

    actual = [
        ComparisonPoint(
            time=m.time.isoformat(),
            density=round(max(0.0, min(1.0, 1.0 - (m.average_speed or 0) / _MAX_SPEED)), 4),
        )
        for m in reversed(measurements)
        if m.average_speed is not None
    ]

    # Her saat dilimi için yalnızca horizon=1 tahmini al (en yakın ufuk, en doğru)
    seen: set[str] = set()
    predicted: list[ComparisonPoint] = []
    for p in sorted(predictions, key=lambda x: x.target_time):
        if p.horizon_hours.value != 1:
            continue
        key = p.target_time.isoformat()
        if key in seen:
            continue
        seen.add(key)
        predicted.append(ComparisonPoint(time=key, density=round(p.density_index, 4)))

    return ComparisonOut(location_code=location_code, actual=actual, predicted=predicted)
