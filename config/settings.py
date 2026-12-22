"""
Uygulama konfigürasyonu — Pydantic Settings ile tip-güvenli config yönetimi.
Tüm ayarlar .env dosyasından veya ortam değişkenlerinden okunur.
"""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
import shlex
from typing import Literal

from pydantic import Field, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    """PostgreSQL / TimescaleDB bağlantı ayarları."""

    model_config = SettingsConfigDict(env_prefix="DB_", env_file=".env", extra="ignore")

    host: str = Field(default="localhost")
    port: int = Field(default=5432)
    name: str = Field(default="istanbul_traffic")
    user: str = Field(default="traffic_user")
    password: str = Field(default="traffic_pass_dev")
    pool_size: int = Field(default=10)
    max_overflow: int = Field(default=20)

    @computed_field  # type: ignore[misc]
    @property
    def url(self) -> str:
        return f"postgresql+asyncpg://{self.user}:{self.password}@{self.host}:{self.port}/{self.name}"

    @computed_field  # type: ignore[misc]
    @property
    def sync_url(self) -> str:
        """Alembic migration'ları için senkron URL."""
        return f"postgresql+psycopg2://{self.user}:{self.password}@{self.host}:{self.port}/{self.name}"


class RedisSettings(BaseSettings):
    """Redis cache ayarları."""

    model_config = SettingsConfigDict(env_prefix="REDIS_", env_file=".env", extra="ignore")

    host: str = Field(default="localhost")
    port: int = Field(default=6379)
    db: int = Field(default=0)
    password: str | None = Field(default=None)
    cache_ttl_seconds: int = Field(default=300)

    @computed_field  # type: ignore[misc]
    @property
    def url(self) -> str:
        if self.password:
            return f"redis://:{self.password}@{self.host}:{self.port}/{self.db}"
        return f"redis://{self.host}:{self.port}/{self.db}"


class WeatherSettings(BaseSettings):
    """Hava durumu API ayarları (Open-Meteo)."""

    model_config = SettingsConfigDict(env_prefix="WEATHER_", env_file=".env", extra="ignore")

    api_base_url: str = Field(default="https://api.open-meteo.com/v1/forecast")
    forecast_days: int = Field(default=7, ge=1, le=16)
    lat: float = Field(default=41.0082)   # İstanbul merkez
    lon: float = Field(default=28.9784)
    timezone: str = Field(default="Europe/Istanbul")


class PredictionSettings(BaseSettings):
    """Tahmin servisi ayarlari."""

    model_config = SettingsConfigDict(env_prefix="PREDICTION_", env_file=".env", extra="ignore")

    horizons_str: str = Field(
        default=",".join(str(h) for h in range(1, 25)),
        alias="PREDICTION_HORIZONS",
    )
    schedule_cron: str = Field(default="0 * * * *")
    default_model: str = Field(default="lightgbm")
    # Son gerçek ölçüm bundan eskiyse tahmin yine üretilir ama degraded (düşük güven) işaretlenir
    max_data_age_hours: int = Field(default=3, ge=1, le=168)

    @computed_field  # type: ignore[misc]
    @property
    def horizons(self) -> list[int]:
        return [int(h.strip()) for h in self.horizons_str.split(",") if h.strip()]


class TkmApiSettings(BaseSettings):
    """İstanbul TKM trafik API ayarları (tkmservices.ibb.gov.tr)."""

    model_config = SettingsConfigDict(env_prefix="TKM_", env_file=".env", extra="ignore")

    base_url: str = Field(default="https://tkmservices.ibb.gov.tr")
    segment_collect_interval_minutes: int = Field(default=1, ge=1, le=60)
    tunnel_sync_hour: int = Field(default=3, ge=0, le=23)
    timeout_seconds: int = Field(default=30, ge=5)
    max_retries: int = Field(default=3, ge=1)


class AppSettings(BaseSettings):
    """Ana uygulama ayarları."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["development", "staging", "production"] = Field(
        default="development", alias="APP_ENV"
    )
    app_name: str = Field(default="istanbul-traffic-prediction", alias="APP_NAME")
    app_version: str = Field(default="0.1.0", alias="APP_VERSION")
    debug: bool = Field(default=True, alias="DEBUG")
    log_level: str = Field(default="DEBUG", alias="LOG_LEVEL")

    api_host: str = Field(default="0.0.0.0", alias="API_HOST")
    api_port: int = Field(default=8000, alias="API_PORT")
    api_prefix: str = Field(default="/api/v1", alias="API_PREFIX")

    cors_origins_str: str = Field(
        default="http://localhost:3000,http://localhost:5173",
        alias="CORS_ORIGINS",
    )

    trusted_hosts_str: str = Field(
        default="localhost,127.0.0.1",
        alias="TRUSTED_HOSTS",
    )

    @computed_field  # type: ignore[misc]
    @property
    def cors_origins(self) -> list[str]:
        return [s.strip() for s in self.cors_origins_str.split(",") if s.strip()]

    @computed_field  # type: ignore[misc]
    @property
    def trusted_hosts(self) -> list[str]:
        return [s.strip() for s in self.trusted_hosts_str.split(",") if s.strip()]

    models_dir: str = Field(default="./models_saved", alias="MODELS_DIR")

    @computed_field  # type: ignore[misc]
    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


class ArchiveSettings(BaseSettings):
    """Backblaze B2 arşivleme ayarları."""

    model_config = SettingsConfigDict(env_prefix="ARCHIVE_", env_file=".env", extra="ignore")

    enabled: bool = Field(default=True)
    local_dir: Path = Field(default=Path("/var/lib/traffic-archive/exports"))
    b2_remote: str = Field(default="b2:traffic-archive")
    retention_hours: int = Field(default=24, ge=1)
    hour_lag: int = Field(default=1, ge=1)
    # Tek run'da işlenecek max saat sayısı — ani sistem yükünü önler
    max_catchup_hours: int = Field(default=3, ge=1, le=24)
    parquet_compression: str = Field(default="snappy")
    parquet_row_group: int = Field(default=100_000, ge=1000)
    rclone_bin: str = Field(default="/usr/bin/rclone")
    rclone_config: str = Field(default="/home/oguzhan/.config/rclone/rclone.conf")
    rclone_timeout_seconds: int = Field(default=300, ge=30)
    rclone_extra_args: str = Field(default="")
    # İçerik İNDİREN yollar (ingest_from_b2, B2 erişim kontrolü, restore drill) bu remote'u kullanır;
    # boşsa b2_remote. B2'nin native indirme host'ları (f00X.backblazeb2.com) BTK engelli, S3 uyumlu
    # endpoint açık. Yükleme/doğrulama/listeleme b2_remote'ta kalır (API/upload host'ları açık).
    download_remote: str = Field(default="")
    # verified saatlerin yerel parquet kopyası bu kadar gün tutulur (backfill kaynağı)
    local_keep_days: int = Field(default=35, ge=1)
    # Bu günden eski DB saatleri yalnız verified ya da geçerli yerel kopyası varsa silinir
    backstop_days: int = Field(default=10, ge=2)
    emergency_disk_pct: float = Field(default=90.0, gt=50, le=100)
    # DB'de verisi kalmamış arşivlenmemiş saatleri yerel kopyadan yükleyen job
    recovery_enabled: bool = Field(default=True)
    recovery_hours_per_run: int = Field(default=12, ge=1, le=500)
    # Backfill CLI parametreleri
    backfill_batch_size: int = Field(default=24, ge=1)
    backfill_delay_seconds: float = Field(default=2.0, ge=0)

    @computed_field  # type: ignore[misc]
    @property
    def rclone_extra_argv(self) -> list[str]:
        return shlex.split(self.rclone_extra_args)


class SegmentForecastSettings(BaseSettings):
    """Tüm TKM segmentleri için 15 dk'lık trafik tahmini (src/segment_forecast)."""

    model_config = SettingsConfigDict(env_prefix="SEGFC_", env_file=".env", extra="ignore")

    enabled: bool = Field(default=True)
    bin_minutes: int = Field(default=15)
    horizons_str: str = Field(default="15,30,60,120,180,360,720,1440", alias="SEGFC_HORIZONS")
    # Eğitim artefaktları: <artifacts_dir>/<sürüm>/ + LATEST
    artifacts_dir: str = Field(default="./models_saved/segment_forecast")
    # 15 dk'lık özetlerin günlük parquet deposu (arşivden ingest + canlıdan günlük export)
    bins_dir: str = Field(default="/var/lib/traffic-archive/segment_bins")
    geometry_path: str = Field(default="./models_saved/segment_forecast/segment_geometry.json")
    # Canlı tahmin: Redis'te tutulma süreleri
    latest_ttl_seconds: int = Field(default=3600, ge=60)
    run_ttl_seconds: int = Field(default=26 * 3600, ge=3600)
    # segment_traffic_15m tablosundan panel için okunacak geçmiş (gün)
    history_days: int = Field(default=7, ge=1, le=20)
    # Profil yenileme penceresi (gün) — haftalık refresh job'u kullanır
    profile_window_days: int = Field(default=56, ge=7)
    # B2'den gün özetlerken (backfill) DuckDB sınırları ve geçici klasör; Pi'de volume altında
    # olmalı (konteyner kök diski küçük), iş bitince silinir
    tmp_dir: str = Field(default="/var/lib/traffic-archive/tmp")
    duckdb_memory_limit: str = Field(default="512MB")
    duckdb_threads: int = Field(default=2, ge=1, le=16)
    # Aylık trainer (cli trainer; compose trainer servisi, systemd timer). Pi'de swap yok: başlamadan
    # MemAvailable bu eşiğin altındaysa tur atlanır
    trainer_days: int = Field(default=120, ge=28)
    trainer_max_train_rows: int = Field(default=1_000_000, ge=50_000)
    trainer_threads: int = Field(default=3, ge=1, le=16)
    trainer_min_mem_gib: float = Field(default=4.0, ge=0)
    trainer_min_decision_days: int = Field(default=6, ge=1)
    trainer_min_improvement: float = Field(default=0.02, ge=0, lt=1)
    trainer_stale_days: int = Field(default=35, ge=1)
    trainer_keep_versions: int = Field(default=3, ge=1)

    @computed_field  # type: ignore[misc]
    @property
    def horizons(self) -> list[int]:
        return [int(h.strip()) for h in self.horizons_str.split(",") if h.strip()]


class AdminSettings(BaseSettings):
    """Admin panel kimlik doğrulama ayarları."""

    model_config = SettingsConfigDict(env_prefix="ADMIN_", env_file=".env", extra="ignore")

    username: str = Field(default="admin")
    password: str = Field(default="admin123")
    jwt_secret: str = Field(default="change-me-in-production-32bytes!!")
    # APP_ENV'den ayrı (APP_ENV=production logları JSON'a çevirir); prod'da compose api ve worker'a "true" verir
    credentials_enforce: bool = Field(default=False)


class NotifySettings(BaseSettings):
    """Alarm bildirim kanalları (src/infrastructure/notify). Kanal yoksa no-op."""

    model_config = SettingsConfigDict(env_prefix="NOTIFY_", env_file=".env", extra="ignore")

    enabled: bool = Field(default=True)
    telegram_bot_token: str | None = Field(default=None)
    telegram_chat_id: str | None = Field(default=None)
    telegram_api_url: str = Field(default="https://api.telegram.org")
    smtp_host: str | None = Field(default=None)
    smtp_port: int = Field(default=587)
    smtp_user: str | None = Field(default=None)
    smtp_password: str | None = Field(default=None)
    smtp_from: str | None = Field(default=None)
    smtp_to: str | None = Field(default=None)
    warning_repeat_hours: float = Field(default=6, gt=0)
    critical_repeat_hours: float = Field(default=1, gt=0)

    @computed_field  # type: ignore[misc]
    @property
    def smtp_recipients(self) -> list[str]:
        return [s.strip() for s in (self.smtp_to or "").split(",") if s.strip()]


class MonitorSettings(BaseSettings):
    """monitor_system / daily_summary job'ları ve dış ölü adam anahtarı."""

    model_config = SettingsConfigDict(
        env_prefix="MONITOR_", env_file=".env", extra="ignore", populate_by_name=True
    )

    enabled: bool = Field(default=True)
    disk_path: str = Field(default="/var/lib/traffic-archive")
    healthcheck_ping_url: str | None = Field(default=None, alias="HEALTHCHECK_PING_URL")


class LocationGuardSettings(BaseSettings):
    """sync_location_segments (eşleme koruması) eşikleri."""

    model_config = SettingsConfigDict(env_prefix="LOCATION_GUARD_", env_file=".env", extra="ignore")

    # Son 24 saatte verisi gelen segment / segment_geometry altında TKM kısmi sayılır; hiçbir şey yazılmaz
    min_coverage: float = Field(default=0.80, ge=0.0, le=1.0)
    # Bir turda bundan fazla lokasyon kırıksa kaynak/geometri sorunu sayılır; yeniden eşleme yapılmaz
    max_remaps: int = Field(default=3, ge=0)


class RetrainSettings(BaseSettings):
    """retrain_location_models (Faz 5): haftalık lokasyon modeli yeniden eğitimi."""

    model_config = SettingsConfigDict(env_prefix="RETRAIN_", env_file=".env", extra="ignore")

    enabled: bool = True
    # TKM arşivinin başı; daha eski gün eğitim verisine girmez
    history_start: date = date(2026, 4, 26)
    min_history_days: int = Field(default=28, ge=1)
    backtest_days: int = Field(default=14, ge=1)
    # (a) varyantı: backtest öncesi bu kadar gün; (b): history_start'tan beri tüm geçmiş
    recent_days: int = Field(default=90, ge=7)
    min_improvement: float = Field(default=0.02, ge=0.0, lt=1.0)
    # Haftalık tur önceki terfiye tam 7.0 gün bırakır; eşik 7 olsa bir saatlik kayma kararı bir hafta öteler
    min_decision_days: float = Field(default=6.0, gt=0)
    min_samples: int = Field(default=168, ge=24)
    keep_versions: int = Field(default=3, ge=1)
    b2_days_per_run: int = Field(default=2, ge=0)


class Settings:
    """
    Tek nokta config erişimi — tüm alt konfigürasyonları birleştirir.
    Facade Pattern: İç karmaşıklığı gizler, basit bir arayüz sunar.
    """

    def __init__(self) -> None:
        self.app = AppSettings()
        self.db = DatabaseSettings()
        self.redis = RedisSettings()
        self.weather = WeatherSettings()
        self.prediction = PredictionSettings()
        self.tkm = TkmApiSettings()
        self.admin = AdminSettings()
        self.archive = ArchiveSettings()
        self.segment_forecast = SegmentForecastSettings()
        self.notify = NotifySettings()
        self.monitor = MonitorSettings()
        self.location_guard = LocationGuardSettings()
        self.retrain = RetrainSettings()


@lru_cache
def get_settings() -> Settings:
    """
    Singleton config instance — lru_cache ile yalnızca bir kez oluşturulur.
    FastAPI Dependency Injection ile kullanım:
        settings: Settings = Depends(get_settings)
    """
    return Settings()
