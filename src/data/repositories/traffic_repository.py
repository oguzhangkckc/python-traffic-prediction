"""
Traffic Repository sınıfı.
ITrafficRepository interface'ini implemente eder.
SQLAlchemy AsyncSession kullanarak veritabanı sorgularını çalıştırır.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.entities.models import TrafficLocation, TrafficMeasurement
from src.core.interfaces import ITrafficRepository
from src.infrastructure.database.models import LocationDB, TrafficMeasurementDB


class TrafficRepository(ITrafficRepository):
    """
    Trafik verileri için PostgreSQL (TimescaleDB) erişim sınıfı.
    Gerektiğinde mock'lanarak test edilebilir.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_location_by_code(self, code: str) -> Optional[TrafficLocation]:
        stmt = select(LocationDB).where(LocationDB.code == code, LocationDB.is_active.is_(True))
        result = await self._session.execute(stmt)
        record = result.scalar_one_or_none()
        
        if record:
            return TrafficLocation.model_validate(record)
        return None

    async def get_all_active_locations(self) -> list[TrafficLocation]:
        stmt = select(LocationDB).where(LocationDB.is_active.is_(True))
        result = await self._session.execute(stmt)
        records = result.scalars().all()
        
        return [TrafficLocation.model_validate(r) for r in records]

    async def save_measurement(self, measurement: TrafficMeasurement) -> None:
        db_obj = TrafficMeasurementDB(
            time=measurement.time,
            location_id=measurement.location_id,
            vehicle_count=measurement.vehicle_count,
            average_speed=measurement.average_speed,
            density_index=measurement.density_index,
            direction=measurement.direction.value if measurement.direction else None,
            source=measurement.source,
        )
        self._session.add(db_obj)
        # Commit context manager tarafından yapılacak

    async def save_measurements_bulk(self, measurements: list[TrafficMeasurement]) -> int:
        db_objects = [
            TrafficMeasurementDB(
                time=m.time,
                location_id=m.location_id,
                vehicle_count=m.vehicle_count,
                average_speed=m.average_speed,
                density_index=m.density_index,
                direction=m.direction.value if m.direction else None,
                source=m.source,
            )
            for m in measurements
        ]
        self._session.add_all(db_objects)
        return len(db_objects)

    async def get_measurements(
        self,
        location_id: int,
        start_time: datetime,
        end_time: datetime,
    ) -> list[TrafficMeasurement]:
        stmt = (
            select(TrafficMeasurementDB)
            .where(
                TrafficMeasurementDB.location_id == location_id,
                TrafficMeasurementDB.time >= start_time,
                TrafficMeasurementDB.time <= end_time,
            )
            .order_by(TrafficMeasurementDB.time.desc())
        )
        result = await self._session.execute(stmt)
        records = result.scalars().all()

        return [TrafficMeasurement.model_validate(r) for r in records]

    async def get_latest_measurement(self, location_id: int) -> Optional[TrafficMeasurement]:
        stmt = (
            select(TrafficMeasurementDB)
            .where(TrafficMeasurementDB.location_id == location_id)
            .order_by(TrafficMeasurementDB.time.desc())
            .limit(1)
        )
        result = await self._session.execute(stmt)
        record = result.scalar_one_or_none()

        if record:
            return TrafficMeasurement.model_validate(record)
        return None

    async def get_free_flow_speeds(
        self, since: datetime, quantile: float = 0.9, min_hours: int = 50
    ) -> dict[int, float]:
        m = TrafficMeasurementDB
        # Segment sınıf tablosundaki oran da serbest akışı p90 sayar; yalnız tkm_segment, model de onunla eğitiliyor
        stmt = (
            select(m.location_id, func.percentile_cont(quantile).within_group(m.average_speed))
            .where(m.time >= since, m.source == "tkm_segment", m.average_speed.is_not(None))
            .group_by(m.location_id)
            .having(func.count() >= min_hours)
        )
        result = await self._session.execute(stmt)
        return {int(loc_id): float(v) for loc_id, v in result.all() if v and v > 0}
