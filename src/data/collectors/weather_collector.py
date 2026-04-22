"""
Open-Meteo hava durumu client implementasyonu.
IWeatherClient interface'ini implemente eder — tamamen ücretsiz, API key gerekmez.

Dökümantasyon: https://open-meteo.com/en/docs
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import openmeteo_requests
import pandas as pd
import requests_cache
from retry_requests import retry

from src.core.entities.models import WeatherData
from src.core.exceptions import WeatherFetchError
from src.core.interfaces import IWeatherClient

logger = logging.getLogger(__name__)

# WMO hava kodu → İnsan okunabilir açıklama
WMO_WEATHER_CODES: dict[int, str] = {
    0: "Açık",
    1: "Genellikle açık", 2: "Parçalı bulutlu", 3: "Kapalı",
    45: "Sisli", 48: "Kırağı",
    51: "Hafif çisenti", 53: "Orta çisenti", 55: "Yoğun çisenti",
    61: "Hafif yağmur", 63: "Orta yağmur", 65: "Kuvvetli yağmur",
    71: "Hafif kar", 73: "Orta kar", 75: "Yoğun kar",
    80: "Hafif sağanak", 81: "Orta sağanak", 82: "Kuvvetli sağanak",
    95: "Gök gürültülü fırtına", 96: "Dolulu fırtına", 99: "Kuvvetli dolulu fırtına",
}


class OpenMeteoWeatherClient(IWeatherClient):
    """
    Open-Meteo API'sinden hava durumu çeken client.
    7 güne kadar saatlik tahmin, geçmiş verileri destekler.
    """

    # İstanbul trafiğini etkileyen hava değişkenleri
    HOURLY_VARIABLES = [
        "temperature_2m",
        "precipitation",
        "rain",
        "snowfall",
        "wind_speed_10m",
        "visibility",
        "weather_code",
        "cloud_cover",
        "relative_humidity_2m",
    ]

    def __init__(self, timezone: str = "Europe/Istanbul") -> None:
        self._timezone = timezone
        self._client = self._build_client()

    def _build_client(self) -> openmeteo_requests.Client:
        """Retry + cache destekli client oluştur."""
        cache_session = requests_cache.CachedSession(
            cache_name=".cache/weather",
            expire_after=1800,   # 30 dakika cache
        )
        retry_session = retry(cache_session, retries=3, backoff_factor=0.5)
        return openmeteo_requests.Client(session=retry_session)

    async def fetch_forecast(
        self,
        lat: float,
        lon: float,
        hours_ahead: int = 24,
    ) -> list[WeatherData]:
        """
        İleri tarihli saatlik hava durumu tahminleri çek.
        Open-Meteo max 16 gün (384 saat) destekler.
        """
        forecast_days = min((hours_ahead // 24) + 1, 16)

        params: dict[str, Any] = {
            "latitude": lat,
            "longitude": lon,
            "hourly": self.HOURLY_VARIABLES,
            "forecast_days": forecast_days,
            "timezone": self._timezone,
        }

        try:
            responses = self._client.weather_api(
                "https://api.open-meteo.com/v1/forecast", params=params
            )
            return self._parse_response(responses[0], lat, lon, is_forecast=True)
        except Exception as e:
            logger.error(f"Open-Meteo forecast fetch failed: {e}")
            raise WeatherFetchError(str(e)) from e

    async def fetch_historical(
        self,
        lat: float,
        lon: float,
        start_date: datetime,
        end_date: datetime,
    ) -> list[WeatherData]:
        """Open-Meteo Historical API'den geçmiş verileri çek."""
        params: dict[str, Any] = {
            "latitude": lat,
            "longitude": lon,
            "start_date": start_date.strftime("%Y-%m-%d"),
            "end_date": end_date.strftime("%Y-%m-%d"),
            "hourly": self.HOURLY_VARIABLES,
            "timezone": self._timezone,
        }

        try:
            responses = self._client.weather_api(
                "https://archive-api.open-meteo.com/v1/archive", params=params
            )
            return self._parse_response(responses[0], lat, lon, is_forecast=False)
        except Exception as e:
            logger.error(f"Open-Meteo historical fetch failed: {e}")
            raise WeatherFetchError(str(e)) from e

    def _parse_response(
        self,
        response: Any,
        lat: float,
        lon: float,
        is_forecast: bool,
    ) -> list[WeatherData]:
        """API yanıtını WeatherData listesine dönüştür."""
        hourly = response.Hourly()

        # Timestamp dizisini oluştur
        times = pd.date_range(
            start=pd.Timestamp(hourly.Time(), unit="s", tz=self._timezone),
            end=pd.Timestamp(hourly.TimeEnd(), unit="s", tz=self._timezone),
            freq=pd.Timedelta(seconds=hourly.Interval()),
            inclusive="left",
        )

        # Değerleri al
        values: dict[str, Any] = {
            var: hourly.Variables(i).ValuesAsNumpy()
            for i, var in enumerate(self.HOURLY_VARIABLES)
        }

        result: list[WeatherData] = []
        now = datetime.utcnow()

        for i, ts in enumerate(times):
            result.append(
                WeatherData(
                    time=ts.to_pydatetime(),
                    location_id=0,           # Repository kaydetmeden önce set edilecek
                    temperature=float(values["temperature_2m"][i]),
                    precipitation=float(values["precipitation"][i]),
                    wind_speed=float(values["wind_speed_10m"][i]),
                    visibility=float(values["visibility"][i]),
                    weather_code=int(values["weather_code"][i]),
                    is_forecast=is_forecast,
                    fetched_at=now,
                )
            )

        logger.info(f"Fetched {len(result)} weather records (forecast={is_forecast})")
        return result

    @staticmethod
    def describe_weather(code: int) -> str:
        """WMO kodunu Türkçe açıklamaya çevir."""
        return WMO_WEATHER_CODES.get(code, "Bilinmeyen")
