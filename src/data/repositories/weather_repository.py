"""
Weather Repository sınıfı.
IWeatherRepository interface'ini implemente eder.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.entities.models import WeatherData
from src.core.interfaces import IWeatherRepository
from src.infrastructure.database.models import WeatherDB


class WeatherRepository(IWeatherRepository):
    """
    Hava durumu verileri için PostgreSQL (TimescaleDB) erişim sınıfı.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save_weather_data(self, data: WeatherData) -> None:
        db_obj = WeatherDB(
            time=data.time,
            location_id=data.location_id,
            temperature=data.temperature,
            precipitation=data.precipitation,
            wind_speed=data.wind_speed,
            visibility=data.visibility,
            weather_code=data.weather_code,
            is_forecast=data.is_forecast,
            fetched_at=data.fetched_at,
        )
        self._session.add(db_obj)

    async def save_weather_bulk(self, data: list[WeatherData]) -> int:
        db_objects = [
            WeatherDB(
                time=d.time,
                location_id=d.location_id,
                temperature=d.temperature,
                precipitation=d.precipitation,
                wind_speed=d.wind_speed,
                visibility=d.visibility,
                weather_code=d.weather_code,
                is_forecast=d.is_forecast,
                fetched_at=d.fetched_at,
            )
            for d in data
        ]
        self._session.add_all(db_objects)
        return len(db_objects)

    async def get_weather_for_time(
        self,
        location_id: int,
        target_time: datetime,
        is_forecast: bool = True,
    ) -> Optional[WeatherData]:
        
        stmt = (
            select(WeatherDB)
            .where(
                WeatherDB.location_id == location_id,
                WeatherDB.time == target_time,
                WeatherDB.is_forecast == is_forecast
            )
            # Eğer aynı saat için birden fazla tahmin çekildiyse en son çekileni (fetched_at desc) al
            .order_by(WeatherDB.fetched_at.desc())
            .limit(1)
        )
        
        result = await self._session.execute(stmt)
        record = result.scalar_one_or_none()
        
        if record:
            return WeatherData.model_validate(record)
        return None

    async def get_weather_range(
        self,
        location_id: int,
        start_time: datetime,
        end_time: datetime,
    ) -> list[WeatherData]:
        stmt = (
            select(WeatherDB)
            .where(
                WeatherDB.location_id == location_id,
                WeatherDB.time >= start_time,
                WeatherDB.time <= end_time,
            )
            .order_by(WeatherDB.time.desc())
        )
        
        result = await self._session.execute(stmt)
        records = result.scalars().all()
        
        return [WeatherData.model_validate(r) for r in records]
