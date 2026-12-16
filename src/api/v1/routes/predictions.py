"""
Tahmin endpoint'leri.
Önce Redis cache'e bakar, yoksa DB'den çeker, yoksa PredictionService ile sıfırdan üretir.
"""

from __future__ import annotations
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from src.api.dependencies import get_prediction_repository, get_prediction_service, get_traffic_repository
from src.infrastructure.database.connection import get_db
from src.core.entities.models import MAX_HORIZON_HOURS, MIN_HORIZON_HOURS
from src.core.exceptions import InsufficientDataError, ModelNotTrainedError
from src.core.interfaces import IPredictionRepository, ITrafficRepository
from src.infrastructure.cache.redis_manager import CacheManager, get_cache_manager
from src.services.prediction_service import PredictionService

router = APIRouter()

CacheDep = Annotated[CacheManager, Depends(get_cache_manager)]
PredictionServiceDep = Annotated[PredictionService, Depends(get_prediction_service)]
TrafficRepoDep = Annotated[ITrafficRepository, Depends(get_traffic_repository)]
PredictionRepoDep = Annotated[IPredictionRepository, Depends(get_prediction_repository)]
DbSession = Annotated[AsyncSession, Depends(get_db)]


class PredictionOut(BaseModel):
    location_code: str
    horizon_hours: int
    target_time: str
    density_index: float
    predicted_count: Optional[int]
    confidence: float
    model_name: str
    cached: bool = False
    degraded: bool = False


ALL_HORIZONS: list[int] = list(range(MIN_HORIZON_HOURS, MAX_HORIZON_HOURS + 1))


def _validate_horizon(horizon: int | None) -> None:
    if horizon is None or MIN_HORIZON_HOURS <= horizon <= MAX_HORIZON_HOURS:
        return

    raise HTTPException(
        status_code=422,
        detail=(
            f"Unsupported prediction horizon '{horizon}h'. "
            f"Valid range: {MIN_HORIZON_HOURS}-{MAX_HORIZON_HOURS}."
        ),
    )


@router.get(
    "/predictions/{location_code}",
    response_model=list[PredictionOut],
    summary="Lokasyon için tüm saatlik tahminleri getir",
)
async def get_predictions(
    location_code: str,
    cache: CacheDep,
    prediction_service: PredictionServiceDep,
    horizon: Annotated[Optional[int], Query(
        description=(
            f"Saat cinsinden tahmin ufku ({MIN_HORIZON_HOURS}-{MAX_HORIZON_HOURS}). "
            "Boş bırakırsanız hepsi gelir."
        ),
        ge=MIN_HORIZON_HOURS,
        le=MAX_HORIZON_HOURS,
    )] = None,
) -> list[PredictionOut]:
    """
    Belirli bir lokasyon (ör: FSM_AVRUPA) için tahmin sonuçlarını döner.
    Eğer Cache ve DB'de yoksa, taze tahmin oluşturulur (Oluşturma kısmı zaman alabilir).
    """
    _validate_horizon(horizon)
    horizons = [horizon] if horizon else list(ALL_HORIZONS)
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
                    horizon_hours=fp.horizon_hours,
                    target_time=fp.target_time.isoformat(),
                    density_index=fp.density_index,
                    predicted_count=fp.predicted_count,
                    confidence=fp.confidence,
                    model_name=fp.model_name,
                    cached=False,
                    degraded=fp.degraded,
                ))
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        except InsufficientDataError as e:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Prediction unavailable for '{location_code}' because "
                    "this location does not have enough historical traffic data yet."
                ),
            ) from e
        except ModelNotTrainedError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e)) from e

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
    cache: CacheDep,
    prediction_service: PredictionServiceDep,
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
    traffic_repo: TrafficRepoDep,
    prediction_repo: PredictionRepoDep,
    session: DbSession,
) -> ComparisonOut:
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=24)

    location = await traffic_repo.get_location_by_code(location_code)
    if not location or not location.id:
        raise HTTPException(status_code=404, detail=f"Location '{location_code}' not found.")

    # segment_traffic'ten saatlik ortalama hız çek (eşleme traffic_locations.segment_ids'te)
    segment_ids = list(location.segment_ids or [])
    actual: list[ComparisonPoint] = []
    if segment_ids:
        rows = await session.execute(
            text("""
                SELECT
                    date_trunc('hour', collected_at + interval '15 minutes') AS hour,
                    AVG(speed_kmh)                                           AS avg_speed
                FROM segment_traffic
                WHERE segment_id = ANY(:sids)
                  AND collected_at >= :start
                  AND collected_at <  :end
                  AND (
                      EXTRACT(MINUTE FROM collected_at) >= 45
                   OR EXTRACT(MINUTE FROM collected_at) <= 15
                  )
                GROUP BY 1
                ORDER BY 1
            """),
            {"sids": segment_ids, "start": start, "end": now},
        )
        for row in rows:
            if row.avg_speed is not None:
                density = round(max(0.0, min(1.0, 1.0 - row.avg_speed / _MAX_SPEED)), 4)
                actual.append(ComparisonPoint(time=row.hour.isoformat(), density=density))

    predictions = await prediction_repo.get_predictions_for_time_range(location.id, start, now)

    seen: set[str] = set()
    predicted: list[ComparisonPoint] = []
    for p in sorted(predictions, key=lambda x: x.target_time):
        if p.horizon_hours != 1:
            continue
        key = p.target_time.isoformat()
        if key in seen:
            continue
        seen.add(key)
        predicted.append(ComparisonPoint(time=key, density=round(p.density_index, 4)))

    return ComparisonOut(location_code=location_code, actual=actual, predicted=predicted)
