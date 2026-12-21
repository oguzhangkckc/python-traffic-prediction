"""
Abstract Interfaces — SOLID: Dependency Inversion Principle (DIP)

Concretion'lara değil, abstraction'lara bağımlı olun.
Her interface, bir implementasyon sözleşmesi tanımlar.
Servisler bu interface'leri alır — test'te mock, prod'da gerçek implementasyon.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Optional

from src.core.entities.models import (
    Prediction,
    TrafficLocation,
    TrafficMeasurement,
    WeatherData,
)


# ─── Repository Interfaces (Data Access Layer) ────────────────────────────────

class ITrafficRepository(ABC):
    """Trafik verisi için repository sözleşmesi."""

    @abstractmethod
    async def get_location_by_code(self, code: str) -> Optional[TrafficLocation]:
        """Koduyla trafik lokasyonu getir."""
        ...

    @abstractmethod
    async def get_all_active_locations(self) -> list[TrafficLocation]:
        """Tüm aktif trafik noktalarını getir."""
        ...

    @abstractmethod
    async def save_measurement(self, measurement: TrafficMeasurement) -> None:
        """Tek ölçümü kaydet."""
        ...

    @abstractmethod
    async def save_measurements_bulk(self, measurements: list[TrafficMeasurement]) -> int:
        """Toplu ölçüm kaydet, kaydedilen sayıyı döndür."""
        ...

    @abstractmethod
    async def get_measurements(
        self,
        location_id: int,
        start_time: datetime,
        end_time: datetime,
    ) -> list[TrafficMeasurement]:
        """Belirli zaman aralığındaki ölçümleri getir."""
        ...

    @abstractmethod
    async def get_latest_measurement(
        self, location_id: int
    ) -> Optional[TrafficMeasurement]:
        """En son ölçümü getir."""
        ...

    @abstractmethod
    async def get_free_flow_speeds(
        self, since: datetime, quantile: float = 0.9, min_hours: int = 50
    ) -> dict[int, float]:
        """Lokasyon id → since'ten beri saatlik ölçülmüş hızın quantile'ı (en az min_hours saatli olanlar)."""
        ...


class IWeatherRepository(ABC):
    """Hava durumu verisi için repository sözleşmesi."""

    @abstractmethod
    async def save_weather_data(self, data: WeatherData) -> None:
        """Tek hava durumu verisi kaydet."""
        ...

    @abstractmethod
    async def save_weather_bulk(self, data: list[WeatherData]) -> int:
        """Toplu hava durumu verisi kaydet."""
        ...

    @abstractmethod
    async def get_weather_for_time(
        self,
        location_id: int,
        target_time: datetime,
        is_forecast: bool = True,
    ) -> Optional[WeatherData]:
        """Belirli bir zaman için hava durumu getir."""
        ...

    @abstractmethod
    async def get_weather_range(
        self,
        location_id: int,
        start_time: datetime,
        end_time: datetime,
    ) -> list[WeatherData]:
        """Zaman aralığındaki tüm hava durumu verilerini getir."""
        ...


class IPredictionRepository(ABC):
    """Tahmin sonuçları için repository sözleşmesi."""

    @abstractmethod
    async def save_prediction(self, prediction: Prediction) -> Prediction:
        """Tahmin kaydet, ID atanmış halini döndür."""
        ...

    @abstractmethod
    async def save_predictions_bulk(self, predictions: list[Prediction]) -> int:
        """Toplu tahmin kaydet."""
        ...

    @abstractmethod
    async def get_latest_predictions(
        self,
        location_id: int,
        horizon_hours: Optional[int] = None,
    ) -> list[Prediction]:
        """Her horizon için en son tahminleri getir."""
        ...

    @abstractmethod
    async def get_predictions_for_time_range(
        self,
        location_id: int,
        start_time: datetime,
        end_time: datetime,
    ) -> list[Prediction]:
        """Belirli zaman aralığındaki tahminleri getir."""
        ...


# ─── Model Interface (Strategy Pattern) ───────────────────────────────────────

class ITrafficModel(ABC):
    """
    ML model sözleşmesi — Strategy Pattern.
    CatBoost, LightGBM, LSTM hepsi bu interface'i implemente eder.
    PredictionService hangi modeli kullanacağını bilmez, sadece bu interface'i bilir.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Model adı (örn: 'catboost', 'lightgbm')."""
        ...

    @property
    @abstractmethod
    def version(self) -> str:
        """Model versiyonu."""
        ...

    @abstractmethod
    def train(self, features: "pd.DataFrame", target: "pd.Series") -> None:  # type: ignore[name-defined]  # noqa: F821
        """Modeli eğit."""
        ...

    @abstractmethod
    def predict(self, features: "pd.DataFrame") -> list[float]:  # type: ignore[name-defined]  # noqa: F821
        """Yoğunluk indeksi tahminleri döndür (0-1 arası)."""
        ...

    @abstractmethod
    def save(self, path: str) -> None:
        """Modeli diske kaydet."""
        ...

    @abstractmethod
    def load(self, path: str) -> None:
        """Modeli diskten yükle."""
        ...

    @abstractmethod
    def get_metrics(self) -> dict[str, float]:
        """Son eğitim metriklerini döndür (MAE, RMSE, R2)."""
        ...


# ─── External Service Interfaces ──────────────────────────────────────────────

class IWeatherClient(ABC):
    """
    Dış hava durumu servisi sözleşmesi.
    Open-Meteo, OpenWeatherMap, vb. tüm implementasyonlar bu interface'i kullanır.
    """

    @abstractmethod
    async def fetch_forecast(
        self,
        lat: float,
        lon: float,
        hours_ahead: int = 24,
    ) -> list[WeatherData]:
        """İleri tarihli saatlik hava durumu tahminleri getir."""
        ...

    @abstractmethod
    async def fetch_historical(
        self,
        lat: float,
        lon: float,
        start_date: datetime,
        end_date: datetime,
    ) -> list[WeatherData]:
        """Geçmiş hava durumu verisi getir."""
        ...


class ITrafficDataCollector(ABC):
    """
    Trafik verisi toplama sözleşmesi.
    İBB API, sensör verisi, manuel upload — hepsi bu interface.
    """

    @abstractmethod
    async def collect(self, location_code: str) -> list[TrafficMeasurement]:
        """Belirtilen lokasyon için güncel trafik verisi topla."""
        ...

    @abstractmethod
    async def is_available(self) -> bool:
        """Veri kaynağı erişilebilir mi?"""
        ...
