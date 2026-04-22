"""
CSV verilerini TimescaleDB'ye yukleyen seed scripti.
Kullanim: python -m src.scripts.seed_data [--csv-path PATH] [--dry-run]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

import pandas as pd
from sqlalchemy import text

# Proje kokunu sys.path'e ekle
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.infrastructure.database.connection import engine

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

DEFAULT_CSV = "datasets_for_preprocessing/07_fsm_avrupa_girisi_weather_dow_tatil.csv"
BATCH_SIZE = 500
LOCATION_ID = 1  # FSM_AVRUPA (init.sql'de tanimli)


def parse_csv(csv_path: str) -> pd.DataFrame:
    """CSV dosyasini oku ve datetime kolonunu olustur."""
    df = pd.read_csv(csv_path, encoding="utf-8-sig")

    # TARİH + ZAMAN -> datetime
    df["datetime"] = pd.to_datetime(df["TARİH"] + " " + df["ZAMAN"], format="%Y-%m-%d %H:%M:%S")

    # Numerik kolonlari zorla
    for col in ["GIDISHIZ", "GIDENARACSAYISI", "RAIN_MM", "SNOWFALL_CM", "TATİL"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(subset=["datetime", "GIDISHIZ"])
    logger.info(f"CSV okundu: {len(df)} satir, tarih araligi: {df['datetime'].min()} - {df['datetime'].max()}")
    return df


async def seed_traffic_measurements(df: pd.DataFrame, dry_run: bool = False) -> int:
    """traffic_measurements tablosuna toplu veri yukle."""
    insert_sql = text("""
        INSERT INTO traffic_measurements (time, location_id, vehicle_count, average_speed, direction, source)
        VALUES (:time, :location_id, :vehicle_count, :average_speed, :direction, :source)
        ON CONFLICT DO NOTHING
    """)

    total = 0
    async with engine.begin() as conn:
        for start in range(0, len(df), BATCH_SIZE):
            batch = df.iloc[start : start + BATCH_SIZE]
            params = [
                {
                    "time": row["datetime"].to_pydatetime(),
                    "location_id": LOCATION_ID,
                    "vehicle_count": int(row["GIDENARACSAYISI"]) if pd.notna(row["GIDENARACSAYISI"]) else None,
                    "average_speed": float(row["GIDISHIZ"]),
                    "direction": "avrupa_to_anadolu",
                    "source": "csv_seed",
                }
                for _, row in batch.iterrows()
            ]
            if not dry_run:
                await conn.execute(insert_sql, params)
            total += len(params)
            logger.info(f"  traffic_measurements: {total}/{len(df)} satir islendi")

    return total


async def seed_weather_data(df: pd.DataFrame, dry_run: bool = False) -> int:
    """weather_data tablosuna toplu veri yukle."""
    insert_sql = text("""
        INSERT INTO weather_data (time, location_id, precipitation, snowfall, is_forecast)
        VALUES (:time, :location_id, :precipitation, :snowfall, :is_forecast)
        ON CONFLICT DO NOTHING
    """)

    total = 0
    async with engine.begin() as conn:
        for start in range(0, len(df), BATCH_SIZE):
            batch = df.iloc[start : start + BATCH_SIZE]
            params = [
                {
                    "time": row["datetime"].to_pydatetime(),
                    "location_id": LOCATION_ID,
                    "precipitation": float(row["RAIN_MM"]) if pd.notna(row["RAIN_MM"]) else 0.0,
                    "snowfall": float(row["SNOWFALL_CM"]) if pd.notna(row["SNOWFALL_CM"]) else 0.0,
                    "is_forecast": False,
                }
                for _, row in batch.iterrows()
            ]
            if not dry_run:
                await conn.execute(insert_sql, params)
            total += len(params)
            logger.info(f"  weather_data: {total}/{len(df)} satir islendi")

    return total


async def main(csv_path: str, dry_run: bool = False) -> None:
    """Ana seed pipeline."""
    logger.info(f"Seed basliyor: {csv_path} (dry_run={dry_run})")

    df = parse_csv(csv_path)

    traffic_count = await seed_traffic_measurements(df, dry_run)
    weather_count = await seed_weather_data(df, dry_run)

    action = "islenecek (dry-run)" if dry_run else "yuklendi"
    logger.info(f"Seed tamamlandi: {traffic_count} traffic, {weather_count} weather kaydi {action}")

    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="CSV -> TimescaleDB seed")
    parser.add_argument("--csv-path", default=DEFAULT_CSV, help="CSV dosya yolu")
    parser.add_argument("--dry-run", action="store_true", help="DB'ye yazmadan dogrula")
    args = parser.parse_args()

    asyncio.run(main(args.csv_path, args.dry_run))
