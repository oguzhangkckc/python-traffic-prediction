"""
Weather Repository sınıfı.
IWeatherRepository interface'ini implemente eder.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.entities.models import WeatherData
from src.core.interfaces import IWeatherRepository
from src.infrastructure.database.models import WeatherDB


# UNIQUE (time, location_id, is_forecast) — migration 0009 ile eklendi.
# Forecast satırları cron'da sürekli yeniden çekilir → en yeni değeri yaz.
_WEATHER_CONFLICT_COLS = ["time", "location_id", "is_forecast"]
_WEATHER_UPDATE_COLS = (
    "temperature", "precipitation", "snowfall",
    "wind_speed", "visibility", "weather_code", "fetched_at",
)


def _weather_upsert_stmt(rows: list[dict]):
    stmt = pg_insert(WeatherDB).values(rows)
    return stmt.on_conflict_do_update(
        index_elements=_WEATHER_CONFLICT_COLS,
        set_={col: getattr(stmt.excluded, col) for col in _WEATHER_UPDATE_COLS},
    )


class WeatherRepository(IWeatherRepository):
    """
    Hava durumu verileri için PostgreSQL (TimescaleDB) erişim sınıfı.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _row(d: WeatherData) -> dict:
        return {
            "time": d.time,
            "location_id": d.location_id,
            "temperature": d.temperature,
            "precipitation": d.precipitation,
            "snowfall": getattr(d, "snowfall", None),
            "wind_speed": d.wind_speed,
            "visibility": d.visibility,
            "weather_code": d.weather_code,
            "is_forecast": d.is_forecast,
            "fetched_at": d.fetched_at,
        }

    async def save_weather_data(self, data: WeatherData) -> None:
        await self._session.execute(_weather_upsert_stmt([self._row(data)]))

    async def save_weather_bulk(self, data: list[WeatherData]) -> int:
        if not data:
            return 0
        rows = [self._row(d) for d in data]
        await self._session.execute(_weather_upsert_stmt(rows))
        return len(rows)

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
