"""
KULLANIMDAN KALDIRILDI (Faz 3): PredictionService artık predictions tablosunu lag olarak
okumuyor; lag'lerin tek kaynağı traffic_measurements. Eksik saatleri gerçek veriyle
`backfill_location_measurements` job'u (ya da aynı adlı CLI) doldurur. Bu script'in yazdığı
gap-fill satırları hiçbir tahmini etkilemez; yalnız tarihsel referans için duruyor.

DB'deki son gerçek veri tarihinden bugüne kadarki eksik saatleri
LightGBM modeliyle tahmin ederek predictions tablosuna yazar.

  - Orijinal traffic_measurements tablosuna dokunulmaz.
  - Her gap saati için horizon_hours=1 (1-adım önceki tahmin zinciri).
  - Kayıtlar is_gap_fill=TRUE ile işaretlenir, DBeaver'dan filtrelenebilir.

Kullanım:
  python -m src.scripts.fill_gap [--model lightgbm] [--dry-run]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.data.preprocessors.feature_engineer import TrafficFeatureEngineer
from src.data.preprocessors.holiday_calendar import is_holiday
from src.infrastructure.database.connection import engine
from src.models.model_factory import ModelFactory

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

LOCATION_ID = 1
LOCATION_LAT = 41.0879
LOCATION_LON = 29.0544
ISTANBUL_TZ = timezone(timedelta(hours=3))
MAX_SPEED = 120.0
BATCH_SIZE = 500
MODELS_DIR = Path("models_saved")


# ── 1. Migrasyon ──────────────────────────────────────────────────────────────

async def ensure_is_gap_fill_column() -> None:
    """predictions tablosuna is_gap_fill kolonu yoksa ekle."""
    async with engine.begin() as conn:
        await conn.execute(text("""
            ALTER TABLE predictions
            ADD COLUMN IF NOT EXISTS is_gap_fill BOOLEAN NOT NULL DEFAULT FALSE
        """))
    logger.info("predictions.is_gap_fill kolonu hazır.")


# ── 2. Gap tespiti ────────────────────────────────────────────────────────────

async def get_last_real_timestamp() -> datetime:
    """traffic_measurements'taki son UTC zamanını döner (orijinal veri)."""
    async with engine.connect() as conn:
        result = await conn.execute(text("""
            SELECT MAX(time)
            FROM traffic_measurements
            WHERE location_id = :loc
        """), {"loc": LOCATION_ID})
        ts = result.scalar()

    if ts is None:
        raise RuntimeError("traffic_measurements tablosunda veri bulunamadı.")

    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts


# ── 3. Geçmiş hız serisi ──────────────────────────────────────────────────────

async def load_history(last_real: datetime, hours: int = 168) -> pd.Series:
    """Son <hours> saatlik trafik hız serisini döner (feature engineering için)."""
    start = last_real - timedelta(hours=hours)
    async with engine.connect() as conn:
        result = await conn.execute(text("""
            SELECT time, average_speed
            FROM traffic_measurements
            WHERE location_id = :loc
              AND time >= :start AND time <= :end
              AND average_speed IS NOT NULL
            ORDER BY time ASC
        """), {"loc": LOCATION_ID, "start": start, "end": last_real})
        rows = result.fetchall()

    if not rows:
        raise RuntimeError("Geçmiş trafik verisi bulunamadı.")

    series = pd.Series(
        {row.time: float(row.average_speed) for row in rows},
        dtype=float,
    ).sort_index()

    logger.info(f"Geçmiş yüklendi: {len(series)} satır "
                f"({series.index[0]} → {series.index[-1]})")
    return series


# ── 4. Hava durumu ────────────────────────────────────────────────────────────

def fetch_weather_archive(start: datetime, end: datetime) -> dict[datetime, dict]:
    """
    Open-Meteo Historical Archive'dan gap dönemi yağış/kar verisini çeker.
    Hata olursa boş dict döner (tüm saatler 0.0 varsayılır).
    """
    try:
        import openmeteo_requests
        import requests_cache
        from retry_requests import retry

        session = requests_cache.CachedSession(".cache/weather_gap", expire_after=3600)
        client = openmeteo_requests.Client(session=retry(session, retries=3, backoff_factor=0.5))

        params = {
            "latitude": LOCATION_LAT,
            "longitude": LOCATION_LON,
            "start_date": start.strftime("%Y-%m-%d"),
            "end_date": end.strftime("%Y-%m-%d"),
            "hourly": ["precipitation", "snowfall"],
            "timezone": "Europe/Istanbul",
        }

        responses = client.weather_api(
            "https://archive-api.open-meteo.com/v1/archive", params=params
        )
        hourly = responses[0].Hourly()

        times = pd.date_range(
            start=pd.Timestamp(hourly.Time(), unit="s", tz="Europe/Istanbul"),
            end=pd.Timestamp(hourly.TimeEnd(), unit="s", tz="Europe/Istanbul"),
            freq=pd.Timedelta(seconds=hourly.Interval()),
            inclusive="left",
        )
        precipitation = hourly.Variables(0).ValuesAsNumpy()
        snowfall = hourly.Variables(1).ValuesAsNumpy()

        weather_map: dict[datetime, dict] = {}
        for i, ts in enumerate(times):
            utc_naive = ts.tz_convert("UTC").replace(tzinfo=None)
            weather_map[utc_naive] = {
                "RAIN_MM": float(precipitation[i]) if not np.isnan(precipitation[i]) else 0.0,
                "SNOWFALL_CM": float(snowfall[i]) if not np.isnan(snowfall[i]) else 0.0,
            }

        logger.info(f"Hava verisi çekildi: {len(weather_map)} saat")
        return weather_map

    except Exception as exc:
        logger.warning(f"Hava verisi alınamadı, 0.0 kullanılacak: {exc}")
        return {}


# ── 5. Model yükleme ──────────────────────────────────────────────────────────

def load_model_and_fe(model_name: str):
    """Eğitilmiş modeli ve feature engineer state'ini yükle."""
    import glob

    model = ModelFactory.create(model_name)
    feature_engineer = TrafficFeatureEngineer()

    candidates = sorted(
        glob.glob(str(MODELS_DIR / model_name / f"{model_name}_*")), reverse=True
    )
    model_loaded = False
    for c in candidates:
        if "_features.joblib" in c:
            continue
        try:
            model.load(c)
            model_loaded = True
            logger.info(f"Model yüklendi: {c}")
            break
        except Exception:
            continue

    if not model_loaded:
        raise RuntimeError(
            f"Eğitilmiş {model_name} modeli bulunamadı. Önce train_model.py çalıştır."
        )

    fe_candidates = sorted(
        glob.glob(str(MODELS_DIR / model_name / "*_features.joblib")), reverse=True
    )
    if fe_candidates:
        feature_engineer.load_state(fe_candidates[0])
        logger.info(f"Feature engineer yüklendi: {fe_candidates[0]}")
    else:
        logger.warning("Feature engineer state bulunamadı, varsayılanlar kullanılacak.")

    return model, feature_engineer


# ── 6. Recursive tahmin ───────────────────────────────────────────────────────

def generate_gap_predictions(
    y_history: pd.Series,
    last_real: datetime,
    now_utc: datetime,
    weather_map: dict[datetime, dict],
    model,
    feature_engineer: TrafficFeatureEngineer,
) -> list[dict]:
    """
    last_real'den now_utc'ye kadar saatlik tahmin üretir.
    Her tahmin bir sonraki adımın lag feature'ına beslenir (recursive).
    """
    y_rec = y_history.copy()
    records = []
    total_steps = int((now_utc - last_real).total_seconds() // 3600)
    logger.info(f"Tahmin edilecek saat sayısı: {total_steps}")

    for step in range(1, total_steps + 1):
        target_utc = last_real + timedelta(hours=step)
        target_ist = target_utc.astimezone(ISTANBUL_TZ)

        weather = weather_map.get(
            target_utc.replace(tzinfo=None),
            {"RAIN_MM": 0.0, "SNOWFALL_CM": 0.0},
        )
        holiday = is_holiday(target_ist)

        X_row = feature_engineer.make_prediction_row(
            ts=target_ist,
            y_history=y_rec,
            weather=weather,
            holiday=holiday,
        )

        speed_pred = float(model.predict(X_row)[0])
        speed_pred = max(0.0, min(MAX_SPEED, speed_pred))
        density = round(1.0 - speed_pred / MAX_SPEED, 4)

        y_rec[target_utc] = speed_pred

        records.append({
            "target_time": target_utc,
            "location_id": LOCATION_ID,
            "horizon_hours": 1,
            "predicted_speed": round(speed_pred, 2),
            "density_index": density,
            "confidence": 0.80,
            "model_name": model.name,
            "model_version": model.version,
            "features_used": json.dumps(X_row.iloc[0].to_dict()),
            "is_gap_fill": True,
        })

        if step % 500 == 0 or step == total_steps:
            logger.info(
                f"  {step}/{total_steps} | "
                f"{target_ist.strftime('%Y-%m-%d %H:%M')} IST | "
                f"hız={speed_pred:.1f} km/h | yoğunluk={density:.2f}"
            )

    return records


# ── 7. DB yazma ───────────────────────────────────────────────────────────────

async def insert_predictions(records: list[dict], dry_run: bool = False) -> int:
    """Tahmin kayıtlarını batch olarak predictions tablosuna yazar."""
    if dry_run:
        logger.info(f"[DRY-RUN] {len(records)} satır yazılacaktı.")
        if records:
            first = records[0]
            last = records[-1]
            logger.info(f"  İlk : {first['target_time']} → hız={first['predicted_speed']}")
            logger.info(f"  Son : {last['target_time']} → hız={last['predicted_speed']}")
        return len(records)

    insert_sql = text("""
        INSERT INTO predictions
            (target_time, location_id, horizon_hours,
             predicted_speed, density_index, confidence,
             model_name, model_version, features_used, is_gap_fill)
        VALUES
            (:target_time, :location_id, :horizon_hours,
             :predicted_speed, :density_index, :confidence,
             :model_name, :model_version, CAST(:features_used AS jsonb), :is_gap_fill)
        ON CONFLICT DO NOTHING
    """)

    total = 0
    async with engine.begin() as conn:
        for start in range(0, len(records), BATCH_SIZE):
            batch = records[start: start + BATCH_SIZE]
            await conn.execute(insert_sql, batch)
            total += len(batch)
            logger.info(f"  DB yazma: {total}/{len(records)} satır")

    return total


# ── Ana pipeline ──────────────────────────────────────────────────────────────

async def main(model_name: str, dry_run: bool) -> None:
    logger.info("=" * 60)
    logger.info("Gap Fill Pipeline Başlıyor")
    logger.info(f"  Model   : {model_name}")
    logger.info(f"  Dry-run : {dry_run}")
    logger.info("=" * 60)

    # 1. predictions tablosuna is_gap_fill kolonu ekle
    if not dry_run:
        await ensure_is_gap_fill_column()
    else:
        logger.info("[DRY-RUN] Kolon ekleme atlandı.")

    # 2. Gap tespiti
    last_real = await get_last_real_timestamp()
    now_utc = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    gap_hours = int((now_utc - last_real).total_seconds() // 3600)

    logger.info(f"Son gerçek veri : {last_real.astimezone(ISTANBUL_TZ).strftime('%Y-%m-%d %H:%M')} IST")
    logger.info(f"Hedef zaman     : {now_utc.astimezone(ISTANBUL_TZ).strftime('%Y-%m-%d %H:%M')} IST")
    logger.info(f"Doldurulacak gap: {gap_hours} saat ({gap_hours / 24:.1f} gün)")

    if gap_hours <= 0:
        logger.info("Gap yok, çıkılıyor.")
        return

    # 3. Geçmiş hız serisi yükle
    y_history = await load_history(last_real, hours=168)

    # 4. Hava verisi çek (Open-Meteo archive)
    weather_map = fetch_weather_archive(
        start=last_real.replace(tzinfo=None),
        end=now_utc.replace(tzinfo=None),
    )

    # 5. Model yükle
    model, feature_engineer = load_model_and_fe(model_name)

    # 6. Recursive tahmin üret
    records = generate_gap_predictions(
        y_history=y_history,
        last_real=last_real,
        now_utc=now_utc,
        weather_map=weather_map,
        model=model,
        feature_engineer=feature_engineer,
    )

    # 7. DB'ye yaz
    written = await insert_predictions(records, dry_run=dry_run)

    logger.info("=" * 60)
    logger.info(f"Tamamlandı: {written} satır "
                f"{'(dry-run, DB değişmedi)' if dry_run else 'predictions tablosuna yazıldı'}")
    logger.info("=" * 60)

    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="DB gap'ini model tahminleriyle doldur")
    parser.add_argument(
        "--model", default="lightgbm",
        choices=["lightgbm", "xgboost", "catboost", "random_forest", "ensemble"],
        help="Kullanılacak model (default: lightgbm)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="DB'ye yazmadan kaç satır üretileceğini göster",
    )
    args = parser.parse_args()

    asyncio.run(main(args.model, args.dry_run))
