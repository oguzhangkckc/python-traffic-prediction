"""
SQLAlchemy ORM Modelleri.
Veritabanı tabloları ile Python objeleri arasındaki köprü.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    JSON,
    CheckConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.infrastructure.database.connection import Base
from src.core.entities.models import (
    MAX_HORIZON_HOURS,
    MIN_HORIZON_HOURS,
)


class LocationDB(Base):
    """traffic_locations tablosunun ORM karşılığı."""

    __tablename__ = "traffic_locations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    code: Mapped[str] = mapped_column(String(50), nullable=False, unique=True, index=True)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lon: Mapped[float] = mapped_column(Float, nullable=False)
    type: Mapped[str] = mapped_column(String(50), server_default="bridge")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    segment_ids: Mapped[Optional[list[int]]] = mapped_column(ARRAY(Integer), nullable=True)
    segment_bearing: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    mapping_updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # İlişkiler (Relationships)
    measurements = relationship("TrafficMeasurementDB", back_populates="location")
    weather = relationship("WeatherDB", back_populates="location")
    predictions = relationship("PredictionDB", back_populates="location")


class TrafficMeasurementDB(Base):
    """traffic_measurements tablosunun ORM karşılığı (TimescaleDB hypertable)."""

    __tablename__ = "traffic_measurements"

    time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    location_id: Mapped[int] = mapped_column(Integer, ForeignKey("traffic_locations.id"), primary_key=True)
    vehicle_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    average_speed: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    density_index: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    direction: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    source: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)

    location = relationship("LocationDB", back_populates="measurements")


class WeatherDB(Base):
    """weather_data tablosunun ORM karşılığı (TimescaleDB hypertable)."""

    __tablename__ = "weather_data"

    time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    location_id: Mapped[int] = mapped_column(Integer, ForeignKey("traffic_locations.id"), primary_key=True)
    temperature: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    precipitation: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    snowfall: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    wind_speed: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    visibility: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    weather_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_forecast: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))

    location = relationship("LocationDB", back_populates="weather")


class PredictionDB(Base):
    """predictions tablosunun ORM karşılığı (TimescaleDB hypertable)."""

    __tablename__ = "predictions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True, server_default=text("now()"))
    target_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    location_id: Mapped[int] = mapped_column(Integer, ForeignKey("traffic_locations.id"), nullable=False)
    horizon_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    predicted_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    predicted_speed: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    density_index: Mapped[float] = mapped_column(Float, nullable=False)
    confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    model_name: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    model_version: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    features_used: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)

    location = relationship("LocationDB", back_populates="predictions")

    __table_args__ = (
        CheckConstraint("density_index BETWEEN 0 AND 1", name="check_density_index"),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="check_confidence"),
        CheckConstraint(
            f"horizon_hours BETWEEN {MIN_HORIZON_HOURS} AND {MAX_HORIZON_HOURS}",
            name="check_horizon",
        ),
    )


class SegmentTrafficDB(Base):
    """segment_traffic tablosunun ORM karşılığı (TimescaleDB hypertable).

    IBB TKM API /v4/SegmentData endpoint'inden 5 dakikada bir beslenir.
    Alan eşleştirmesi: S→segment_id, V→speed_kmh, C→congestion_class, T→data_type, D→data_time
    """

    __tablename__ = "segment_traffic"

    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    segment_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    data_date: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    speed_kmh: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    congestion_class: Mapped[Optional[int]] = mapped_column(SmallInteger, nullable=True)
    data_type: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    data_time: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)


class TunnelSegmentDB(Base):
    """tunnel_segments tablosunun ORM karşılığı."""

    __tablename__ = "tunnel_segments"

    segment_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class ArchiveStateDB(Base):
    """archive_state tablosunun ORM karşılığı.

    Her satır tek bir saatlik arşivleme işleminin durumunu tutar.
    Cleanup için güvenlik kapısı: status='verified' olmadan DB'den silme yapılamaz.
    """

    __tablename__ = "archive_state"

    table_name: Mapped[str] = mapped_column(String(50), primary_key=True)
    hour_bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    # pending → exported → uploaded → verified → cleaned  (veya herhangi adımda failed)
    # lost: DB'de verisi, yerel kopyası ve B2'de nesnesi olmayan saat (terminal; kurtarma job'u yazar)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default=text("'pending'"))
    row_count: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    file_size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    b2_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    exported_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    uploaded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    cleaned_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    retry_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("0"))
    # Son deneme anı; failed saatin bir sonraki denemesi retry_count'a göre geri çekilir (migration 0018)
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class SegmentGeometryDB(Base):
    """segment_geometry tablosunun ORM karşılığı.

    TKM API /v3/Segments/{page} endpoint'inden tek seferlik doldurulur.
    coordinates: [[lat, lon], ...] formatında JSONB.
    """

    __tablename__ = "segment_geometry"

    segment_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    coordinates: Mapped[list] = mapped_column(JSONB, nullable=False)
    district: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class SegmentTraffic15mDB(Base):
    """segment_traffic'in 15 dakikalık medyan özeti (hypertable, 21 gün retention).

    Canlı segment tahmin paneli bu tablodan okunur. Toplama mantığı arşiv bin
    parquet'leriyle aynıdır (src/segment_forecast/ingest.py).
    """

    __tablename__ = "segment_traffic_15m"

    bin_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    segment_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    speed_kmh: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    speed_mean: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    congestion_class: Mapped[Optional[int]] = mapped_column(SmallInteger, nullable=True)
    n_obs: Mapped[Optional[int]] = mapped_column(SmallInteger, nullable=True)


class SegmentForecastMetricDB(Base):
    """Canlı segment tahminlerinin saat × ufuk toplu doğruluğu (target_bin = saatin başı; 0022)."""

    __tablename__ = "segment_forecast_metrics"

    target_bin: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    horizon_min: Mapped[int] = mapped_column(Integer, primary_key=True)
    model_version: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    served: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)   # model | persistence | profile
    n: Mapped[int] = mapped_column(Integer, nullable=False)
    mae_kmh: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    rmse_kmh: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    class_acc: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    macro_f1: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    class_within1: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    jam_precision: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    jam_recall: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    jam_n: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    jam_mae_kmh: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    persistence_mae_kmh: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    persistence_jam_mae_kmh: Mapped[Optional[float]] = mapped_column(Float(precision=24), nullable=True)
    evaluated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class CalendarOverrideDB(Base):
    """Elle girilen takvim istisnaları; holidays paketine göre önceliklidir.

    Okuma senkron takvim fonksiyonlarından değil, holiday_calendar.refresh_calendar_overrides()
    ile process içi cache'e yapılır.
    """

    __tablename__ = "calendar_overrides"
    __table_args__ = (
        CheckConstraint("kind IN ('holiday', 'half_day', 'workday')", name="ck_calendar_overrides_kind"),
    )

    date: Mapped[date] = mapped_column(Date, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class ModelRegistryDB(Base):
    """Lokasyon modellerinin sürümleri; model_loader aktif sürümü buradan okur (Faz 5)."""

    __tablename__ = "model_registry"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    version: Mapped[str] = mapped_column(String(50), nullable=False)
    location_id: Mapped[Optional[int]] = mapped_column(ForeignKey("traffic_locations.id"), nullable=True)
    horizon_hours: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    metrics: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    artifact_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    is_active: Mapped[Optional[bool]] = mapped_column(Boolean, server_default=text("false"))
    trained_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    backup_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class LocationForecastMetricDB(Base):
    """Günlük canlı tahmin doğruluğu: dünkü tahminler × gerçekleşen tkm_segment ölçümü (Faz 5.4)."""

    __tablename__ = "location_forecast_metrics"

    date: Mapped[date] = mapped_column(Date, primary_key=True)
    location_id: Mapped[int] = mapped_column(
        ForeignKey("traffic_locations.id", ondelete="CASCADE"), primary_key=True
    )
    horizon_hours: Mapped[int] = mapped_column(Integer, primary_key=True)
    model_version: Mapped[str] = mapped_column(String(50), primary_key=True)
    model_name: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)   # lightgbm | profile (0021)
    n: Mapped[int] = mapped_column(Integer, nullable=False)
    mae_kmh: Mapped[float] = mapped_column(Float, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
