"""
Tahmin endpoint'leri.
Önce Redis cache'e bakar, yoksa DB'den çeker, yoksa PredictionService ile sıfırdan üretir.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from src.api.dependencies import get_prediction_service
from src.core.entities.models import PredictionHorizon
from src.core.exceptions import InsufficientDataError, ModelNotTrainedError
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
