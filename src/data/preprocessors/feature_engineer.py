"""
Trafik tahmini icin feature engineering modulu.
Notebook'lardaki ozellik muhendisligi kodunu production'a tasir.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

import joblib
import numpy as np
import pandas as pd

from src.data.preprocessors.holiday_calendar import LOCAL_TZ, is_holiday

logger = logging.getLogger(__name__)


# Modeller 2025 CSV'sinin yerel (İstanbul) saatleriyle eğitildi; canlıda zaman UTC gelir.
# Takvim özellikleri ve seasonal_mean anahtarı her zaman yerel saatten; tz'siz zaman yerel sayılır.
def local_time(ts: datetime | pd.Timestamp) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    if ts.tzinfo is None:
        return ts
    return ts.tz_convert(LOCAL_TZ).tz_localize(None)


def _local_index(index: pd.Index) -> pd.DatetimeIndex:
    index = pd.DatetimeIndex(index)
    if index.tz is None:
        return index
    return index.tz_convert(LOCAL_TZ).tz_localize(None)


class TrafficFeatureEngineer:
    """
    Trafik verisi icin ozellik muhendisligi.
    Egitim ve tahmin zamaninda ayni feature'lari uretir.
    Stateful: seasonal_mean ve global_mean hesaplar, serialize edilebilir.
    """

    TARGET = "GIDISHIZ"
    LAGS = [1, 2, 3, 24, 48, 168]
    ROLLING_WINDOWS = [24, 168]

    FEATURE_COLS = [
        "hour_sin", "hour_cos",
        "dow_sin", "dow_cos",
        "month_sin", "month_cos",
        "day_sin", "day_cos",
        "GIDISHIZ_lag_1", "GIDISHIZ_lag_2", "GIDISHIZ_lag_3",
        "GIDISHIZ_lag_24", "GIDISHIZ_lag_48", "GIDISHIZ_lag_168",
        "GIDISHIZ_roll24", "GIDISHIZ_roll168",
        "RAIN_MM", "SNOWFALL_CM", "TATİL",
    ]

    def __init__(self) -> None:
        self.seasonal_mean: dict[tuple[int, int], float] = {}
        self.global_mean: float = 70.0

    def prepare_dataframe(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Ham dataframe'i feature-engineered hale getirir.
        Beklenen kolonlar: datetime index veya TARIH+ZAMAN, GIDISHIZ, RAIN_MM, SNOWFALL_CM, TATIL
        """
        df = df.copy()

        # Datetime index olustur (eger yoksa)
        if "datetime" not in df.columns and "TARİH" in df.columns:
            df["datetime"] = pd.to_datetime(df["TARİH"] + " " + df["ZAMAN"], format="%Y-%m-%d %H:%M:%S")

        if "datetime" in df.columns:
            df = df.set_index("datetime").sort_index()

        # Numerik donusum
        for col in ["GIDISHIZ", "GIDENARACSAYISI", "RAIN_MM", "SNOWFALL_CM", "TATİL"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")

        # Eksik degerleri doldur
        if "RAIN_MM" not in df.columns:
            df["RAIN_MM"] = 0.0
        if "SNOWFALL_CM" not in df.columns:
            df["SNOWFALL_CM"] = 0.0
        if "TATİL" not in df.columns:
            df["TATİL"] = df.index.map(lambda dt: 1 if is_holiday(dt) else 0)

        df["RAIN_MM"] = df["RAIN_MM"].fillna(0.0)
        df["SNOWFALL_CM"] = df["SNOWFALL_CM"].fillna(0.0)
        df["TATİL"] = df["TATİL"].fillna(0).astype(int)

        local = _local_index(df.index)

        # Seasonal mean hesapla (saat + gun kombinasyonu)
        df["_hour"] = local.hour
        df["_dow"] = local.dayofweek
        self.seasonal_mean = df.groupby(["_hour", "_dow"])[self.TARGET].mean().to_dict()
        self.global_mean = float(df[self.TARGET].mean())

        # Eksik GIDISHIZ degerlerini interpolate et
        df[self.TARGET] = df[self.TARGET].interpolate(method="time")
        # Kalan NaN'lari seasonal mean ile doldur
        mask = df[self.TARGET].isna()
        if mask.any():
            df.loc[mask, self.TARGET] = df.loc[mask].apply(
                lambda row: self.seasonal_mean.get((row["_hour"], row["_dow"]), self.global_mean),
                axis=1,
            )

        # Cyclical temporal features
        df["hour_sin"] = np.sin(2 * np.pi * df["_hour"] / 24)
        df["hour_cos"] = np.cos(2 * np.pi * df["_hour"] / 24)
        df["dow_sin"] = np.sin(2 * np.pi * df["_dow"] / 7)
        df["dow_cos"] = np.cos(2 * np.pi * df["_dow"] / 7)
        df["month_sin"] = np.sin(2 * np.pi * local.month / 12)
        df["month_cos"] = np.cos(2 * np.pi * local.month / 12)
        df["day_sin"] = np.sin(2 * np.pi * local.day / 31)
        df["day_cos"] = np.cos(2 * np.pi * local.day / 31)

        # Lag features
        for lag in self.LAGS:
            df[f"GIDISHIZ_lag_{lag}"] = df[self.TARGET].shift(lag)

        # Rolling features
        for window in self.ROLLING_WINDOWS:
            df[f"GIDISHIZ_roll{window}"] = df[self.TARGET].rolling(window=window, min_periods=1).mean()

        # Yardimci kolonlari temizle
        df = df.drop(columns=["_hour", "_dow"], errors="ignore")

        return df

    def prepare_training_data(self, df: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
        """
        Egitim icin X ve y verisini hazirlar.
        Ilk 168 satiri NaN lag'ler nedeniyle duser.
        """
        df = self.prepare_dataframe(df)

        # Lag NaN'lari nedeniyle basi kes
        max_lag = max(self.LAGS)
        df = df.iloc[max_lag:]
        df = df.dropna(subset=self.FEATURE_COLS)

        X = df[self.FEATURE_COLS]
        y = df[self.TARGET]

        logger.info(f"Training data hazir: {len(X)} satir, {len(self.FEATURE_COLS)} feature")
        return X, y

    def make_prediction_row(
        self,
        ts: datetime,
        y_history: pd.Series,
        weather: dict | None = None,
        holiday: bool = False,
    ) -> pd.DataFrame:
        """
        Tek bir zaman damgasi icin tahmin feature row'u olusturur.
        Recursive forecasting icin kullanilir.

        Args:
            ts: Hedef zaman damgasi
            y_history: Gecmis hiz degerleri (datetime index'li Series)
            weather: {"RAIN_MM": float, "SNOWFALL_CM": float} veya None
            holiday: Tatil gunu mu
        """
        weather = weather or {}
        local = local_time(ts)
        hour = local.hour
        dow = local.weekday()
        month = local.month
        day = local.day

        row = {
            "hour_sin": np.sin(2 * np.pi * hour / 24),
            "hour_cos": np.cos(2 * np.pi * hour / 24),
            "dow_sin": np.sin(2 * np.pi * dow / 7),
            "dow_cos": np.cos(2 * np.pi * dow / 7),
            "month_sin": np.sin(2 * np.pi * month / 12),
            "month_cos": np.cos(2 * np.pi * month / 12),
            "day_sin": np.sin(2 * np.pi * day / 31),
            "day_cos": np.cos(2 * np.pi * day / 31),
            "RAIN_MM": weather.get("RAIN_MM", 0.0),
            "SNOWFALL_CM": weather.get("SNOWFALL_CM", 0.0),
            "TATİL": 1 if holiday else 0,
        }

        # Lag features
        for lag in self.LAGS:
            lag_time = ts - timedelta(hours=lag)
            row[f"GIDISHIZ_lag_{lag}"] = self._get_history_value(y_history, lag_time)

        # Rolling features
        for window in self.ROLLING_WINDOWS:
            vals = []
            for h in range(window):
                t = ts - timedelta(hours=h + 1)
                v = self._get_history_value(y_history, t)
                if v is not None:
                    vals.append(v)
            row[f"GIDISHIZ_roll{window}"] = np.mean(vals) if vals else self.global_mean

        return pd.DataFrame([row])[self.FEATURE_COLS]

    def _get_history_value(self, y_history: pd.Series, ts: datetime) -> float | None:
        """Gecmis serisinden en yakin degeri al."""
        local = local_time(ts)
        seasonal = self.seasonal_mean.get((local.hour, local.weekday()), self.global_mean)
        idx = y_history.index
        if len(idx) == 0:
            return seasonal
        ts_pd = pd.Timestamp(ts)
        if ts_pd in idx:
            return float(y_history[ts_pd])
        nearest_idx = idx.get_indexer([ts_pd], method="nearest")[0]
        if nearest_idx >= 0 and abs((idx[nearest_idx] - ts_pd).total_seconds()) < 3600:
            return float(y_history.iloc[nearest_idx])
        return seasonal

    def save_state(self, path: str) -> None:
        """Feature engineer state'ini serialize et."""
        state = {
            "seasonal_mean": self.seasonal_mean,
            "global_mean": self.global_mean,
        }
        joblib.dump(state, path)
        logger.info(f"Feature engineer state kaydedildi: {path}")

    def load_state(self, path: str) -> None:
        """Feature engineer state'ini yukle."""
        state = joblib.load(path)
        self.seasonal_mean = state["seasonal_mean"]
        self.global_mean = state["global_mean"]
        logger.info(f"Feature engineer state yuklendi: {path}")
