"""
Domain Entity'leri — iş mantığının temel veri yapıları.

Pydantic BaseModel kullanılarak:
  - Tip güvenliği sağlanır
  - Otomatik validasyon yapılır
  - JSON serializasyonu kolaylaşır
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator


class TrafficDirection(str, Enum):
    """Trafik yönü. Köprü dedektörleri için Avrupa↔Anadolu, diğerleri için gidiş/dönüş."""
    AVRUPA_TO_ANADOLU = "avrupa_to_anadolu"
    ANADOLU_TO_AVRUPA = "anadolu_to_avrupa"
    GIDIS = "gidis"
    DONUS = "donus"
    BOTH = "both"


_BRIDGE_CODE_PREFIXES = ("FSM_", "D100_15TEMMUZ_")


def location_direction(code: str) -> TrafficDirection:
    """Lokasyon kodundan traffic_measurements.direction etiketi (seed_data ile aynı)."""
    donus = code.endswith("_DONUS")
    if code.startswith(_BRIDGE_CODE_PREFIXES):
        return TrafficDirection.ANADOLU_TO_AVRUPA if donus else TrafficDirection.AVRUPA_TO_ANADOLU
    return TrafficDirection.DONUS if donus else TrafficDirection.GIDIS


class LocationType(str, Enum):
    """Trafik ölçüm noktası türü."""
    BRIDGE = "bridge"
    INTERSECTION = "intersection"
    HIGHWAY = "highway"
    TUNNEL = "tunnel"


MIN_HORIZON_HOURS = 1
MAX_HORIZON_HOURS = 24


# ─── Location Entity ──────────────────────────────────────────────────────────

class TrafficLocation(BaseModel):
    """Trafik ölçüm noktası."""

    id: Optional[int] = None
    name: str = Field(..., max_length=100, examples=["FSM Boğaz Köprüsü - Avrupa Girişi"])
    code: str = Field(..., max_length=50, examples=["FSM_AVRUPA"])
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)
    type: LocationType = LocationType.BRIDGE
    is_active: bool = True
    created_at: Optional[datetime] = None
    segment_ids: Optional[list[int]] = None       # TKM segment eşlemesi; ilk eleman birincil
    segment_bearing: Optional[float] = None
    mapping_updated_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


# ─── Traffic Measurement Entity ───────────────────────────────────────────────

class TrafficMeasurement(BaseModel):
    """Ham trafik ölçümü."""

    time: datetime
    location_id: int
    vehicle_count: Optional[int] = Field(default=None, ge=0)
    average_speed: Optional[float] = Field(default=None, ge=0, le=300)
    density_index: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    direction: Optional[TrafficDirection] = None
    source: str = Field(default="manual", max_length=50)

    model_config = {"from_attributes": True}


# ─── Weather Entity ───────────────────────────────────────────────────────────

class WeatherData(BaseModel):
    """Saatlik hava durumu verisi."""

    time: datetime
    location_id: int
    temperature: Optional[float] = None      # °C
    precipitation: Optional[float] = None    # mm (rain)
    snowfall: Optional[float] = None         # cm
    wind_speed: Optional[float] = None       # km/h
    visibility: Optional[float] = None       # metre
    weather_code: Optional[int] = None       # WMO kodu
    is_forecast: bool = False
    fetched_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


# ─── Prediction Entity ────────────────────────────────────────────────────────

class Prediction(BaseModel):
    """Trafik tahmin sonucu."""

    id: Optional[int] = None
    created_at: Optional[datetime] = None
    target_time: datetime                                    # Tahmin hedef zamanı
    location_id: int
    horizon_hours: int = Field(..., ge=MIN_HORIZON_HOURS, le=MAX_HORIZON_HOURS)  # Kaç saat ileri (1-24)
    predicted_count: Optional[int] = Field(default=None, ge=0)
    predicted_speed: Optional[float] = Field(default=None, ge=0)
    density_index: float = Field(..., ge=0.0, le=1.0)       # Ana tahmin değeri
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)  # Model güven skoru
    model_name: str = Field(default="catboost", max_length=50)
    model_version: str = Field(default="1.0.0", max_length=50)
    features_used: Optional[dict] = None
    # Son gerçek ölçüm PREDICTION_MAX_DATA_AGE_HOURS'tan eski → seasonal fallback (DB'ye yazılmaz;
    # cache ve API yanıtında taşınır)
    degraded: bool = False

    @field_validator("density_index", "confidence")
    @classmethod
    def round_float(cls, v: float) -> float:
        return round(v, 4)

    model_config = {"from_attributes": True}


class PredictionBatch(BaseModel):
    """Çoklu horizon için tahmin seti — tek lokasyon, tüm ufuklar."""

    location_id: int
    location_code: str
    generated_at: datetime
    predictions: list[Prediction]

    @property
    def horizons(self) -> list[int]:
        return [p.horizon_hours for p in self.predictions]
