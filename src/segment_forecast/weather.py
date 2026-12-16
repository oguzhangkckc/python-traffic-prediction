"""
Opsiyonel şehir geneli hava durumu özellikleri (yağmur, kar).

Eğitimde geçmiş saatlik hava (Open-Meteo Archive), canlıda tahmin (weather_data tablosu veya
Open-Meteo Forecast) kullanılır. Eğitimde hava kullanılmadıysa canlıda da kullanılmaz
(artefakttaki meta.use_weather belirler) — train/serve tutarlılığı.
"""

from __future__ import annotations

import logging
from datetime import date

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

ISTANBUL_LAT, ISTANBUL_LON = 41.03, 29.00
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"


def load_weather_file(path: str) -> pd.DataFrame:
    """Kolonlar: time (UTC veya tz'li), rain_mm, snowfall_cm."""
    df = pd.read_parquet(path) if str(path).endswith(".parquet") else pd.read_csv(path)
    df["time"] = pd.to_datetime(df["time"], utc=True)
    return df[["time", "rain_mm", "snowfall_cm"]]


def fetch_open_meteo_archive(start: date, end: date, lat: float = ISTANBUL_LAT, lon: float = ISTANBUL_LON) -> pd.DataFrame:
    import httpx

    params = {
        "latitude": lat, "longitude": lon,
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "hourly": "rain,snowfall", "timezone": "UTC",
    }
    r = httpx.get(ARCHIVE_URL, params=params, timeout=60)
    r.raise_for_status()
    h = r.json()["hourly"]
    return pd.DataFrame({
        "time": pd.to_datetime(h["time"], utc=True),
        "rain_mm": np.asarray(h["rain"], dtype=float),
        "snowfall_cm": np.asarray(h["snowfall"], dtype=float),
    })


def weather_arrays(df: pd.DataFrame | None, times_utc: pd.DatetimeIndex) -> dict[str, np.ndarray] | None:
    """Saatlik hava → her bin için değer (bin'in ait olduğu saat)."""
    if df is None or df.empty:
        return None
    s = df.set_index(pd.to_datetime(df["time"], utc=True)).sort_index()
    s = s[~s.index.duplicated(keep="last")]
    hours = times_utc.floor("h")
    rain = s["rain_mm"].reindex(hours).to_numpy(dtype=np.float32)
    snow = s["snowfall_cm"].reindex(hours).to_numpy(dtype=np.float32)
    return {"rain": rain, "snow": snow}
