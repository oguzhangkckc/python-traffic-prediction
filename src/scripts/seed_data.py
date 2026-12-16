"""
CSV verilerini TimescaleDB'ye yükleyen seed scripti.

Tek lokasyon:
    python -m src.scripts.seed_data --location FSM_AVRUPA \\
        --csv-path datasets_for_preprocessing/locations/fsm_avrupa.csv

Tümü (preprocess_locations --all sonrası):
    python -m src.scripts.seed_data --all
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

import pandas as pd
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.infrastructure.database.connection import engine

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

BATCH_SIZE = 500
LOCATIONS_DIR = Path("datasets_for_preprocessing/locations")

# location_code → (csv_filename, direction_label_for_traffic_measurements)
LOCATION_REGISTRY = {
    "FSM_AVRUPA":                  ("fsm_avrupa.csv",                  "avrupa_to_anadolu"),
    "FSM_AVRUPA_DONUS":            ("fsm_avrupa_donus.csv",            "anadolu_to_avrupa"),
    "D100_15TEMMUZ_AVRUPA":        ("d100_15temmuz_avrupa.csv",        "avrupa_to_anadolu"),
    "D100_15TEMMUZ_AVRUPA_DONUS":  ("d100_15temmuz_avrupa_donus.csv",  "anadolu_to_avrupa"),
    "D100_KARTAL":                 ("d100_kartal.csv",                 "gidis"),
    "D100_KARTAL_DONUS":           ("d100_kartal_donus.csv",           "donus"),
    "D100_KOZYATAGI":              ("d100_kozyatagi.csv",              "gidis"),
    "D100_KOZYATAGI_DONUS":        ("d100_kozyatagi_donus.csv",        "donus"),
    "KUMKAPI":                     ("kumkapi.csv",                     "gidis"),
    "KUMKAPI_DONUS":               ("kumkapi_donus.csv",               "donus"),
    "CAGLAYAN":                    ("caglayan.csv",                    "gidis"),
    "CAGLAYAN_DONUS":              ("caglayan_donus.csv",              "donus"),
}

DEFAULT_LOCATION = "FSM_AVRUPA"


def parse_csv(csv_path: str) -> pd.DataFrame:
    """CSV dosyasını oku ve datetime kolonunu oluştur."""
    df = pd.read_csv(csv_path, encoding="utf-8-sig")
    # CSV saatleri İstanbul yerel saati. tz'siz bırakılırsa asyncpg onu çalışan sürecin saat
    # dilimiyle yorumlar (Docker'da UTC → 3 saat kayma); açıkça işaretle.
    df["datetime"] = pd.to_datetime(
        df["TARİH"] + " " + df["ZAMAN"], format="%Y-%m-%d %H:%M:%S"
    ).dt.tz_localize("Europe/Istanbul")
    for col in ["GIDISHIZ", "GIDENARACSAYISI", "RAIN_MM", "SNOWFALL_CM", "TATİL"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["datetime", "GIDISHIZ"])
    logger.info(f"CSV okundu: {csv_path} ({len(df)} satır, {df['datetime'].min()} - {df['datetime'].max()})")
    return df


async def resolve_location_id(conn, location_code: str) -> int:
    row = (await conn.execute(
        text("SELECT id FROM traffic_locations WHERE code = :c"), {"c": location_code}
    )).first()
    if not row:
        raise RuntimeError(f"Lokasyon kodu DB'de yok: {location_code}. init.sql veya alembic upgrade head çalıştırılmalı.")
    return int(row[0])


async def seed_traffic_measurements(
    df: pd.DataFrame, location_id: int, direction: str, dry_run: bool = False
) -> int:
    insert_sql = text("""
        INSERT INTO traffic_measurements (time, location_id, vehicle_count, average_speed, direction, source)
        VALUES (:time, :location_id, :vehicle_count, :average_speed, :direction, :source)
        ON CONFLICT (time, location_id) DO NOTHING
    """)

    total = 0
    async with engine.begin() as conn:
        for start in range(0, len(df), BATCH_SIZE):
            batch = df.iloc[start : start + BATCH_SIZE]
            params = [
                {
                    "time": row["datetime"].to_pydatetime(),
                    "location_id": location_id,
                    "vehicle_count": int(row["GIDENARACSAYISI"]) if pd.notna(row["GIDENARACSAYISI"]) else None,
                    "average_speed": float(row["GIDISHIZ"]),
                    "direction": direction,
                    "source": "csv_seed",
                }
                for _, row in batch.iterrows()
            ]
            if not dry_run:
                await conn.execute(insert_sql, params)
            total += len(params)
        logger.info(f"  traffic_measurements: {total} satır (loc_id={location_id}, dir={direction})")

    return total


async def seed_weather_data(df: pd.DataFrame, location_id: int, dry_run: bool = False) -> int:
    insert_sql = text("""
        INSERT INTO weather_data (time, location_id, precipitation, snowfall, is_forecast)
        VALUES (:time, :location_id, :precipitation, :snowfall, :is_forecast)
        ON CONFLICT (time, location_id, is_forecast) DO NOTHING
    """)

    total = 0
    async with engine.begin() as conn:
        for start in range(0, len(df), BATCH_SIZE):
            batch = df.iloc[start : start + BATCH_SIZE]
            params = [
                {
                    "time": row["datetime"].to_pydatetime(),
                    "location_id": location_id,
                    "precipitation": float(row["RAIN_MM"]) if pd.notna(row["RAIN_MM"]) else 0.0,
                    "snowfall": float(row["SNOWFALL_CM"]) if pd.notna(row["SNOWFALL_CM"]) else 0.0,
                    "is_forecast": False,
                }
                for _, row in batch.iterrows()
            ]
            if not dry_run:
                await conn.execute(insert_sql, params)
            total += len(params)
        logger.info(f"  weather_data: {total} satır (loc_id={location_id})")

    return total


async def seed_one(location_code: str, csv_path: str, dry_run: bool = False) -> None:
    if location_code not in LOCATION_REGISTRY:
        raise ValueError(f"Bilinmeyen location_code: {location_code}. Geçerli: {list(LOCATION_REGISTRY)}")
    _, direction = LOCATION_REGISTRY[location_code]

    logger.info(f"Seed başlıyor: {location_code} ← {csv_path} (dry_run={dry_run})")
    df = parse_csv(csv_path)

    async with engine.connect() as conn:
        location_id = await resolve_location_id(conn, location_code)

    await seed_traffic_measurements(df, location_id, direction, dry_run)
    await seed_weather_data(df, location_id, dry_run)


async def main(args: argparse.Namespace) -> None:
    try:
        if args.all:
            for code, (fname, _direction) in LOCATION_REGISTRY.items():
                csv_path = LOCATIONS_DIR / fname
                if not csv_path.exists():
                    logger.warning(f"Atlandı (CSV yok): {csv_path}")
                    continue
                await seed_one(code, str(csv_path), args.dry_run)
        else:
            csv_path = args.csv_path or str(LOCATIONS_DIR / LOCATION_REGISTRY[args.location][0])
            await seed_one(args.location, csv_path, args.dry_run)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="CSV -> TimescaleDB seed")
    parser.add_argument("--location", default=DEFAULT_LOCATION, help="Lokasyon kodu (LOCATION_REGISTRY)")
    parser.add_argument("--csv-path", help="CSV dosya yolu (verilmezse registry'den çözülür)")
    parser.add_argument("--all", action="store_true", help="LOCATION_REGISTRY'deki tüm lokasyonları seed et")
    parser.add_argument("--dry-run", action="store_true", help="DB'ye yazmadan doğrula")
    args = parser.parse_args()

    asyncio.run(main(args))
