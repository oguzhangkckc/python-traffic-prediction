"""
Ham IBB dedektör CSV'sinden her (dedektör, yön) kombinasyonu için
07_*_weather_dow_tatil.csv eşdeğeri bir dosya üretir.

Notebook'taki adımların tamamı (kolon seç, araç sayısı türet, dedektör filtrele,
Open-Meteo Archive'den geçmiş hava verisi çek, haftanın günü, tatil flag'i)
parametrik olarak burada koşar.

Tek lokasyon:
    python -m src.scripts.preprocess_locations \\
        --detector-id 90 --direction gidis --location-code FSM_AVRUPA

Tümü:
    python -m src.scripts.preprocess_locations --all
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Iterable

import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

DEFAULT_RAW_CSV = "datasets_for_preprocessing/01_fsm_veritalebi.csv"
DEFAULT_OUTPUT_DIR = "datasets_for_preprocessing/locations"
WEATHER_CACHE_DIR = "datasets_for_preprocessing/weather_cache"

DOW_TR = {
    0: "Pazartesi", 1: "Salı", 2: "Çarşamba", 3: "Perşembe",
    4: "Cuma", 5: "Cumartesi", 6: "Pazar",
}


@dataclass(frozen=True)
class LocationSpec:
    detector_id: int
    detector_name_filter: str
    location_code: str
    lat: float
    lon: float
    direction: str  # "gidis" | "donus"


# Detector → (location_code_gidis, location_code_donus, name, lat, lon)
DETECTORS = {
    90:  ("FSM_AVRUPA",            "FSM_AVRUPA_DONUS",            "FSM Avrupa Girişi",                              41.0879, 29.0544),
    60:  ("D100_15TEMMUZ_AVRUPA",  "D100_15TEMMUZ_AVRUPA_DONUS",  "D100 15 Temmuz Şehitler Köprüsü Avrupa Girişi", 41.0419, 29.0344),
    558: ("D100_KARTAL",           "D100_KARTAL_DONUS",           "D100 Kartal Kavşağı",                            40.9100, 29.1908),
    499: ("D100_KOZYATAGI",        "D100_KOZYATAGI_DONUS",        "D100 Kozyatağı",                                 40.9772, 29.1042),
    188: ("KUMKAPI",               "KUMKAPI_DONUS",               "Kumkapı Sahil",                                  41.0030, 28.9710),
    529: ("CAGLAYAN",              "CAGLAYAN_DONUS",              "Çağlayan SSK",                                   41.0699, 28.9710),
}


def iter_all_specs() -> Iterable[LocationSpec]:
    for det_id, (gidis_code, donus_code, name, lat, lon) in DETECTORS.items():
        yield LocationSpec(det_id, name, gidis_code, lat, lon, "gidis")
        yield LocationSpec(det_id, name, donus_code, lat, lon, "donus")


def fetch_weather(lat: float, lon: float, start_date: str, end_date: str) -> pd.DataFrame:
    """Open-Meteo Archive'den saatlik yağmur/kar çek (lat/lon'a göre cache'lenir)."""
    cache_dir = Path(WEATHER_CACHE_DIR)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_key = f"weather_{lat:.4f}_{lon:.4f}_{start_date}_{end_date}.csv"
    cache_path = cache_dir / cache_key

    if cache_path.exists():
        logger.info(f"  hava cache hit: {cache_path.name}")
        w = pd.read_csv(cache_path)
        w["datetime_hour"] = pd.to_datetime(w["datetime_hour"])
        return w

    logger.info(f"  hava fetch: lat={lat}, lon={lon}, {start_date} → {end_date}")
    r = requests.get(
        "https://archive-api.open-meteo.com/v1/archive",
        params={
            "latitude": lat,
            "longitude": lon,
            "start_date": start_date,
            "end_date": end_date,
            "hourly": "rain,snowfall",
            "timezone": "Europe/Istanbul",
        },
        timeout=60,
    )
    r.raise_for_status()
    data = r.json()
    w = pd.DataFrame({
        "datetime_hour": pd.to_datetime(data["hourly"]["time"]),
        "RAIN_MM": data["hourly"]["rain"],
        "SNOWFALL_CM": data["hourly"]["snowfall"],
    })
    w.to_csv(cache_path, index=False, encoding="utf-8-sig")
    return w


def build_holiday_dates(min_year: int, max_year: int) -> set:
    """Türkiye resmi + dini bayram + arife tarih kümesi."""
    import holidays  # late import — sadece preprocessing'de gerekli
    from datetime import timedelta as _td

    dates = set()
    for d, name in holidays.Turkey(years=range(min_year, max_year + 1)).items():
        d = pd.to_datetime(d).normalize()
        dates.add(d)
        name = str(name)
        is_religious = ("Ramazan Bayramı" in name) or ("Kurban Bayramı" in name)
        if is_religious:
            dates.add((d - _td(days=1)).normalize())  # arife
    return dates


def preprocess_one(spec: LocationSpec, raw_df: pd.DataFrame, holidays_set: set, output_dir: Path) -> Path:
    """Tek (dedektör, yön) kombinasyonu için 07_*_weather_dow_tatil.csv eşdeğeri üretir."""
    logger.info(f"→ {spec.location_code} (det={spec.detector_id}, dir={spec.direction})")

    df = raw_df[raw_df["DEDEKTOR"] == spec.detector_id].copy()
    if df.empty:
        raise RuntimeError(f"Detector {spec.detector_id} için satır yok")

    # Yöne göre hız + araç sayısı seçimi
    if spec.direction == "gidis":
        speed_col, count_a, count_b = "GIDISHIZ", "GUAT", "GKAT"
    elif spec.direction == "donus":
        speed_col, count_a, count_b = "DONUSHIZ", "DUAT", "DKAT"
    else:
        raise ValueError(f"Geçersiz yön: {spec.direction}")

    df[count_a] = pd.to_numeric(df[count_a], errors="coerce").fillna(0)
    df[count_b] = pd.to_numeric(df[count_b], errors="coerce").fillna(0)
    df["GIDENARACSAYISI"] = (df[count_a] + df[count_b]).astype(int)
    df["GIDISHIZ"] = pd.to_numeric(df[speed_col], errors="coerce")

    df["datetime"] = pd.to_datetime(
        df["TARİH"].astype(str).str.strip() + " " + df["ZAMAN"].astype(str).str.strip(),
        format="%Y-%m-%d %H:%M:%S",
    )
    df["datetime_hour"] = df["datetime"].dt.floor("h")

    # Hava durumu
    start_date = df["datetime"].min().date().isoformat()
    end_date = df["datetime"].max().date().isoformat()
    weather = fetch_weather(spec.lat, spec.lon, start_date, end_date)
    df = df.merge(weather, on="datetime_hour", how="left")

    # Haftanın günü
    df["DAY_OF_WEEK_NUMBER"] = df["datetime"].dt.dayofweek
    df["DAY_OF_WEEK"] = df["DAY_OF_WEEK_NUMBER"].map(DOW_TR)

    # Tatil
    df["TATİL"] = df["datetime"].dt.normalize().isin(holidays_set).astype(int)

    # Final şema: TARİH, DEDEKTOR, DEDEKTORADI, ZAMAN, GIDISHIZ, GIDENARACSAYISI,
    #            RAIN_MM, SNOWFALL_CM, DAY_OF_WEEK_NUMBER, DAY_OF_WEEK, TATİL
    out_cols = [
        "TARİH", "DEDEKTOR", "DEDEKTORADI", "ZAMAN",
        "GIDISHIZ", "GIDENARACSAYISI",
        "RAIN_MM", "SNOWFALL_CM",
        "DAY_OF_WEEK_NUMBER", "DAY_OF_WEEK", "TATİL",
    ]
    out = df[out_cols].copy()
    out = out.dropna(subset=["GIDISHIZ"])

    output_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{spec.location_code.lower()}.csv"
    path = output_dir / fname
    out.to_csv(path, index=False, encoding="utf-8-sig")
    logger.info(f"  yazıldı: {path} ({len(out)} satır)")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description="Ham IBB CSV → per-location preprocessed CSV")
    parser.add_argument("--raw-csv", default=DEFAULT_RAW_CSV, help="Ham IBB CSV yolu")
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR, help="Çıktı dizini")
    parser.add_argument("--all", action="store_true", help="Tüm dedektör×yön kombinasyonlarını işle")
    parser.add_argument("--detector-id", type=int, help="Tek dedektör ID")
    parser.add_argument("--direction", choices=["gidis", "donus"], help="Tek yön")
    args = parser.parse_args()

    logger.info(f"Ham CSV okunuyor: {args.raw_csv}")
    raw_df = pd.read_csv(args.raw_csv)
    raw_df["DEDEKTORADI"] = raw_df["DEDEKTORADI"].astype(str).str.strip()

    # Tatiller (raw_df'in tarih aralığına göre)
    raw_df["_tarih"] = pd.to_datetime(raw_df["TARİH"], format="%Y-%m-%d")
    min_year = raw_df["_tarih"].dt.year.min()
    max_year = raw_df["_tarih"].dt.year.max()
    raw_df.drop(columns=["_tarih"], inplace=True)
    holidays_set = build_holiday_dates(int(min_year), int(max_year))
    logger.info(f"Tatil seti hazırlandı: {len(holidays_set)} tarih")

    output_dir = Path(args.output_dir)

    if args.all:
        specs = list(iter_all_specs())
    else:
        if args.detector_id is None or args.direction is None:
            parser.error("Tek lokasyon için --detector-id ve --direction zorunlu")
        if args.detector_id not in DETECTORS:
            parser.error(f"Bilinmeyen detector_id: {args.detector_id}. Geçerli: {list(DETECTORS)}")
        gidis_code, donus_code, name, lat, lon = DETECTORS[args.detector_id]
        code = gidis_code if args.direction == "gidis" else donus_code
        specs = [LocationSpec(args.detector_id, name, code, lat, lon, args.direction)]

    for spec in specs:
        preprocess_one(spec, raw_df, holidays_set, output_dir)

    logger.info(f"Tamamlandı: {len(specs)} dosya üretildi → {output_dir}")


if __name__ == "__main__":
    main()
