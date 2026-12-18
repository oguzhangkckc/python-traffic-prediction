"""Yeniden eğitim verisi (Faz 5.1): tkm_segment saatlik ölçümleri + Open-Meteo arşiv havası + takvim.

Özellikler canlıdakiyle (TrafficFeatureEngineer.make_prediction_row) aynı tanımla, tam saatlik UTC ızgarada:
lag'ler t-L saatin ölçümü; rolling W = t-1..t-W ortalaması, penceredeki eksik saat seasonal_mean ile
(canlıdaki _get_history_value gibi). Eksik saat doldurulmaz, interpolasyon yok.

Örnek kuralı: hedef saatin ölçümü var, altı lag'in hepsi var, iki rolling penceresinde de saatlerin
≥ %75'i gerçek ölçüm. Bundan önce full_days_only < MIN_DAY_HOURS ölçülü saatli günleri (kurtarılmış
birkaç saatlik günler) tamamen çıkarır: ne örnek, ne lag/rolling girdisi, ne seasonal_mean olurlar.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
from sqlalchemy import text

from src.data.preprocessors.feature_engineer import TrafficFeatureEngineer
from src.data.preprocessors.holiday_calendar import LOCAL_TZ, is_holiday

logger = logging.getLogger(__name__)

TARGET = TrafficFeatureEngineer.TARGET
FEATURE_COLS = TrafficFeatureEngineer.FEATURE_COLS
LAGS = TrafficFeatureEngineer.LAGS
WINDOWS = TrafficFeatureEngineer.ROLLING_WINDOWS
MIN_ROLL_COVERAGE = 0.75
MIN_DAY_HOURS = 20
HOUR = pd.Timedelta(hours=1)
WEATHER_CACHE_KEEP = timedelta(days=21)

_SERIES_SQL = text("""
    SELECT time, average_speed FROM traffic_measurements
    WHERE location_id = :loc AND source = 'tkm_segment' AND time >= :lo AND time < :hi
      AND average_speed IS NOT NULL
    ORDER BY time
""")


async def load_series(session: Any, location_id: int, lo: datetime, hi: datetime) -> pd.Series:
    rows = (await session.execute(_SERIES_SQL, {"loc": location_id, "lo": lo, "hi": hi})).all()
    if not rows:
        return pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"), name=TARGET)
    index = pd.DatetimeIndex([r.time for r in rows]).tz_convert("UTC")
    return pd.Series([float(r.average_speed) for r in rows], index=index, name=TARGET)


def local_index(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    return index.tz_convert(LOCAL_TZ).tz_localize(None)


def history_days(speed: pd.Series) -> int:
    """En az MIN_DAY_HOURS saati ölçülmüş yerel gün sayısı."""
    if speed.empty:
        return 0
    counts = pd.Series(1, index=local_index(speed.dropna().index)).groupby(lambda t: t.date()).sum()
    return int((counts >= MIN_DAY_HOURS).sum())


def full_days_only(speed: pd.Series) -> pd.Series:
    """< MIN_DAY_HOURS saati ölçülmüş yerel günlerin saatleri NaN. Eğitim örnekleri, lag/rolling girdisi,
    fit_state ve profil bununla hesaplanır; backtest geçmişi ve hedefleri (canlı gibi) maskesiz seriden."""
    if speed.empty:
        return speed
    days = np.asarray(local_index(speed.index).date)
    counts = pd.Series(speed.notna().to_numpy(int)).groupby(days).transform("sum").to_numpy()
    return speed.where(counts >= MIN_DAY_HOURS)


def hourly_grid(start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
    """[start, end) UTC saat başları."""
    return pd.date_range(start.floor("h"), end.floor("h") - HOUR, freq="h", tz="UTC") if end > start else \
        pd.DatetimeIndex([], tz="UTC")


def seasonal_table(fe: TrafficFeatureEngineer) -> np.ndarray:
    """(24, 7): yerel saat × haftanın günü → seasonal_mean (yoksa global_mean)."""
    table = np.full((24, 7), fe.global_mean, dtype=float)
    for (hour, dow), value in fe.seasonal_mean.items():
        if value is not None and np.isfinite(value):
            table[int(hour), int(dow)] = float(value)
    return table


def fit_state(speed: pd.Series) -> TrafficFeatureEngineer:
    """Eğitim diliminden seasonal_mean / global_mean (prepare_dataframe ile aynı anahtar: yerel saat, gün)."""
    present = speed.dropna()
    fe = TrafficFeatureEngineer()
    if present.empty:
        return fe
    local = local_index(present.index)
    grouped = present.groupby([local.hour, local.dayofweek]).mean()
    fe.seasonal_mean = {(int(h), int(d)): float(v) for (h, d), v in grouped.items()}
    fe.global_mean = float(present.mean())
    return fe


@dataclass
class Calendar:
    """Izgaranın saat başına takvim özellikleri (yerel saatten)."""

    index: pd.DatetimeIndex
    hour: np.ndarray
    dow: np.ndarray
    features: pd.DataFrame   # hour/dow/month/day sin-cos + TATİL

    @classmethod
    def of(cls, index: pd.DatetimeIndex) -> Calendar:
        local = local_index(index)
        hour = np.asarray(local.hour)
        dow = np.asarray(local.dayofweek)
        month = np.asarray(local.month)
        day = np.asarray(local.day)
        days = pd.Index(local.date)
        holiday = {d: is_holiday(d) for d in days.unique()}
        frame = pd.DataFrame({
            "hour_sin": np.sin(2 * np.pi * hour / 24), "hour_cos": np.cos(2 * np.pi * hour / 24),
            "dow_sin": np.sin(2 * np.pi * dow / 7), "dow_cos": np.cos(2 * np.pi * dow / 7),
            "month_sin": np.sin(2 * np.pi * month / 12), "month_cos": np.cos(2 * np.pi * month / 12),
            "day_sin": np.sin(2 * np.pi * day / 31), "day_cos": np.cos(2 * np.pi * day / 31),
            "TATİL": np.array([1 if holiday[d] else 0 for d in days], dtype=int),
        }, index=index)
        return cls(index, hour, dow, frame)


WeatherFetch = Callable[..., pd.DataFrame]


def archive_weather(lat: float, lon: float, start: str, end: str, cache_dir: Path) -> pd.DataFrame:
    from src.scripts.preprocess_locations import fetch_weather

    return fetch_weather(lat, lon, start, end, cache_dir=cache_dir)


def prune_weather_cache(cache_dir: Path, now: float | None = None, keep: timedelta = WEATHER_CACHE_KEEP) -> int:
    """Bitiş tarihi her hafta değiştiği için eski cache dosyaları birikir."""
    if not cache_dir.is_dir():
        return 0
    cutoff = (now if now is not None else time.time()) - keep.total_seconds()
    removed = 0
    for path in cache_dir.glob("weather_*.csv"):
        if path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def weather_frame(
    lat: float, lon: float, index: pd.DatetimeIndex, today: date, cache_dir: Path,
    fetch: WeatherFetch = archive_weather,
) -> tuple[pd.DataFrame, int]:
    """Izgaraya hizalı RAIN_MM / SNOWFALL_CM; arşivde olmayan saat 0. Dönüş: (frame, ızgaranın dün dahil
    kısmında arşivde bulunmayan saat sayısı)."""
    out = pd.DataFrame({"RAIN_MM": 0.0, "SNOWFALL_CM": 0.0}, index=index)
    if index.empty:
        return out, 0
    local = local_index(index)
    start = local.min().date()
    end = min(local.max().date(), today - timedelta(days=1))
    if end < start:
        return out, 0
    raw = fetch(round(float(lat), 2), round(float(lon), 2), start.isoformat(), end.isoformat(), cache_dir)
    times = pd.DatetimeIndex(pd.to_datetime(raw["datetime_hour"])).tz_localize(LOCAL_TZ).tz_convert("UTC")
    w = pd.DataFrame({"RAIN_MM": pd.to_numeric(raw["RAIN_MM"], errors="coerce").to_numpy(),
                      "SNOWFALL_CM": pd.to_numeric(raw["SNOWFALL_CM"], errors="coerce").to_numpy()}, index=times)
    w = w[~w.index.duplicated()].reindex(index)
    archived = pd.Series(local.date, index=index) <= end
    missing = int((w["RAIN_MM"].isna() & archived.to_numpy()).sum())
    return w.fillna(0.0), missing


@dataclass
class FeatureFrame:
    """Tam saatlik ızgarada özellikler + hedef + örnek maskesi."""

    frame: pd.DataFrame       # FEATURE_COLS + GIDISHIZ (eksik saatte NaN)
    valid: pd.Series          # bool: eğitim örneği olabilir mi

    def samples(self, lo: pd.Timestamp, hi: pd.Timestamp) -> tuple[pd.DataFrame, pd.Series]:
        mask = self.valid & (self.frame.index >= lo) & (self.frame.index < hi)
        rows = self.frame[mask]
        return rows[FEATURE_COLS], rows[TARGET]


def build_features(speed: pd.Series, weather: pd.DataFrame, calendar: Calendar,
                   fe: TrafficFeatureEngineer) -> FeatureFrame:
    """speed: ızgaraya reindex edilmiş seri (eksik saat NaN); weather ve calendar aynı ızgarada."""
    y = speed.to_numpy(dtype=float)
    present = ~np.isnan(y)
    seasonal = seasonal_table(fe)[calendar.hour, calendar.dow]
    filled = pd.Series(np.where(present, y, seasonal), index=speed.index)
    have = pd.Series(present.astype(float), index=speed.index)

    frame = calendar.features.copy()
    frame["RAIN_MM"] = weather["RAIN_MM"].to_numpy()
    frame["SNOWFALL_CM"] = weather["SNOWFALL_CM"].to_numpy()
    valid = pd.Series(present, index=speed.index)
    for lag in LAGS:
        col = speed.shift(lag)
        frame[f"GIDISHIZ_lag_{lag}"] = col
        valid &= col.notna()
    for window in WINDOWS:
        frame[f"GIDISHIZ_roll{window}"] = filled.shift(1).rolling(window, min_periods=window).mean()
        coverage = have.shift(1).rolling(window, min_periods=window).mean()
        valid &= coverage >= MIN_ROLL_COVERAGE
    frame[TARGET] = speed
    return FeatureFrame(frame[FEATURE_COLS + [TARGET]], valid.fillna(False).astype(bool))
