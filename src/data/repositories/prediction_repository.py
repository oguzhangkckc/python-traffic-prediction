"""
Prediction Repository sınıfı.
IPredictionRepository interface'ini implemente eder.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.entities.models import Prediction, PredictionHorizon
from src.core.interfaces import IPredictionRepository
from src.infrastructure.database.models import PredictionDB


class PredictionRepository(IPredictionRepository):
    """
    Model tahminleri için PostgreSQL (TimescaleDB) erişim sınıfı.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save_prediction(self, prediction: Prediction) -> Prediction:
        db_obj = PredictionDB(
            target_time=prediction.target_time,
            location_id=prediction.location_id,
            horizon_hours=prediction.horizon_hours.value,
            predicted_count=prediction.predicted_count,
            predicted_speed=prediction.predicted_speed,
            density_index=prediction.density_index,
            confidence=prediction.confidence,
            model_name=prediction.model_name,
            model_version=prediction.model_version,
            features_used=prediction.features_used,
        )
        self._session.add(db_obj)
        await self._session.flush() # ID almak için veritabanına sorguyu yolla ama commit etme
        
        # Pydantic entity'e döndür
        prediction.id = db_obj.id
        prediction.created_at = db_obj.created_at
        return prediction

    async def save_predictions_bulk(self, predictions: list[Prediction]) -> int:
        db_objects = [
            PredictionDB(
                target_time=p.target_time,
                location_id=p.location_id,
                horizon_hours=p.horizon_hours.value,
                predicted_count=p.predicted_count,
                predicted_speed=p.predicted_speed,
                density_index=p.density_index,
                confidence=p.confidence,
                model_name=p.model_name,
                model_version=p.model_version,
                features_used=p.features_used,
            )
            for p in predictions
        ]
        self._session.add_all(db_objects)
        return len(db_objects)

    async def get_latest_predictions(
        self,
        location_id: int,
        horizon_hours: Optional[PredictionHorizon] = None,
    ) -> list[Prediction]:
        
        stmt = (
            select(PredictionDB)
            .where(PredictionDB.location_id == location_id)
        )
        
        if horizon_hours:
            stmt = stmt.where(PredictionDB.horizon_hours == horizon_hours.value)
            
        # Her horizon için en son kalemi getirecek query mantığı: 
        # TimescaleDB için en iyisi `DISTINCT ON` kullanımıdır.
        stmt = stmt.distinct(PredictionDB.horizon_hours)
        stmt = stmt.order_by(PredictionDB.horizon_hours, PredictionDB.created_at.desc())
        
        result = await self._session.execute(stmt)
        records = result.scalars().all()
        
        return [Prediction.model_validate(r) for r in records]

    async def get_predictions_for_time_range(
        self,
        location_id: int,
        start_time: datetime,
        end_time: datetime,
    ) -> list[Prediction]:
        stmt = (
            select(PredictionDB)
            .where(
                PredictionDB.location_id == location_id,
                PredictionDB.target_time >= start_time,
                PredictionDB.target_time <= end_time,
            )
            .order_by(PredictionDB.target_time.desc())
        )
        
        result = await self._session.execute(stmt)
        records = result.scalars().all()
        
        return [Prediction.model_validate(r) for r in records]
