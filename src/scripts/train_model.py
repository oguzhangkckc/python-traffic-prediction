"""
Model egitim pipeline'i.

  --source db (varsayılan): tkm_segment saatlik ölçümleri + Open-Meteo arşiv havası + takvim (Faz 5.1;
      özellik/örnek kuralı src/services/training_data.py). RETRAIN_HISTORY_START'tan bugüne tüm veriyle
      eğitir, MODELS_DIR'e yeni sürüm yazar, model_registry'ye pasif kaydeder (--activate ile aktif).
      Haftalık otomatik yol: retrain_location_models job'u (src/services/retrain.py).
  --source csv: 2025 dedektör CSV'si → models_saved/ (imajdaki 1.0.0 modellerinin üretildiği yol).

Kullanim:
  python -m src.scripts.train_model --location KUMKAPI [--activate]
  python -m src.scripts.train_model --source csv --model lightgbm --version 1.0.0 --location FSM_AVRUPA
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.data.preprocessors.feature_engineer import TrafficFeatureEngineer
from src.models.model_factory import ModelFactory

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

DEFAULT_CSV = "datasets_for_preprocessing/07_fsm_avrupa_girisi_weather_dow_tatil.csv"
MODELS_DIR = Path("models_saved")


def load_csv_data(csv_path: str) -> pd.DataFrame:
    """CSV'den egitim verisini yukle."""
    df = pd.read_csv(csv_path, encoding="utf-8-sig")
    logger.info(f"CSV yuklendi: {len(df)} satir")
    return df


async def register_model_in_db(
    name: str, version: str, location_code: str, metrics: dict, artifact_path: str
) -> None:
    """Egitilmis modeli model_registry tablosuna kaydet."""
    from sqlalchemy import text
    from src.infrastructure.database.connection import engine

    async with engine.begin() as conn:
        # Onceki aktif modeli deaktive et
        await conn.execute(
            text("""
                UPDATE model_registry
                SET is_active = FALSE
                WHERE name = :name AND location_id = (
                    SELECT id FROM traffic_locations WHERE code = :location_code
                ) AND is_active = TRUE
            """),
            {"name": name, "location_code": location_code},
        )

        # Yeni modeli kaydet
        await conn.execute(
            text("""
                INSERT INTO model_registry (name, version, location_id, metrics, artifact_path, is_active)
                VALUES (
                    :name, :version,
                    (SELECT id FROM traffic_locations WHERE code = :location_code),
                    :metrics, :artifact_path, TRUE
                )
                ON CONFLICT (name, version, location_id, horizon_hours) DO UPDATE
                SET metrics = :metrics, artifact_path = :artifact_path, is_active = TRUE, trained_at = NOW()
            """),
            {
                "name": name,
                "version": version,
                "location_code": location_code,
                "metrics": json.dumps(metrics),
                "artifact_path": artifact_path,
            },
        )

    await engine.dispose()
    logger.info(f"Model DB'ye kaydedildi: {name} v{version} ({location_code})")


def get_model_extension(model_name: str) -> str:
    """Model tipi icin dosya uzantisi."""
    extensions = {
        "catboost": ".cbm",
        "lightgbm": ".lgbm.joblib",
        "xgboost": ".xgb.json",
        "random_forest": ".rf.joblib",
        "ensemble": "",  # Dizin olarak kaydedilir
    }
    return extensions.get(model_name, ".joblib")


async def main(
    model_name: str,
    version: str,
    location_code: str,
    csv_path: str,
    register_db: bool = True,
) -> None:
    """Ana egitim pipeline."""
    logger.info(f"Egitim basliyor: model={model_name}, version={version}, location={location_code}")

    # 1. Veri yukle
    df = load_csv_data(csv_path)

    # 2. Feature engineering
    feature_engineer = TrafficFeatureEngineer()
    X, y = feature_engineer.prepare_training_data(df)
    logger.info(f"Feature engineering tamamlandi: {X.shape}")

    # 3. Model olustur
    model = ModelFactory.create(model_name, version)
    logger.info(f"Model olusturuldu: {model.name} v{model.version}")

    # 4. Egit
    logger.info("Model egitimi basliyor...")
    model.train(X, y)

    # 5. Metrikleri yazdir
    metrics = model.get_metrics()
    logger.info("=" * 50)
    logger.info(f"MODEL METRIKLERI ({model_name} v{version})")
    logger.info(f"  RMSE : {metrics.get('rmse', 'N/A'):.4f}")
    logger.info(f"  MAE  : {metrics.get('mae', 'N/A'):.4f}")
    logger.info(f"  R2   : {metrics.get('r2', 'N/A'):.4f}")
    logger.info("=" * 50)

    # 6. Model artifactini kaydet
    ext = get_model_extension(model_name)
    artifact_name = f"{model_name}_{location_code}_{version}{ext}"
    artifact_path = MODELS_DIR / model_name / artifact_name
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    model.save(str(artifact_path))
    logger.info(f"Model kaydedildi: {artifact_path}")

    # 7. Feature engineer state'ini kaydet
    fe_state_path = MODELS_DIR / model_name / f"{model_name}_{location_code}_{version}_features.joblib"
    feature_engineer.save_state(str(fe_state_path))

    # 8. DB'ye kaydet
    if register_db:
        try:
            await register_model_in_db(
                name=model_name,
                version=version,
                location_code=location_code,
                metrics=metrics,
                artifact_path=str(artifact_path),
            )
        except Exception as e:
            logger.warning(f"Model DB kaydinda hata (model dosyasi yine de kaydedildi): {e}")

    logger.info("Egitim tamamlandi!")


async def main_db(model_name: str, version: str | None, location_code: str, register_db: bool,
                  activate: bool) -> None:
    """DB'deki tkm_segment geçmişiyle tek lokasyon eğitimi (tüm geçerli örnekler, holdout yok)."""
    from datetime import timezone

    from config.settings import get_settings
    from src.data.repositories.model_registry_repository import ModelRegistryRepository
    from src.infrastructure.database.connection import AsyncSessionLocal, engine
    from src.services import training_data as td
    from src.services.model_store import BUNDLED_DIR, SOURCE_TKM, new_version, save_version
    from src.services.retrain import load_locations

    settings = get_settings()
    if Path(settings.app.models_dir).resolve() == BUNDLED_DIR.resolve():
        raise SystemExit("MODELS_DIR imajdaki/repodaki models_saved/: TKM sürümleri kalıcı dizine yazılır "
                         "(prod: MODELS_DIR=/var/lib/traffic-archive/models)")
    now = datetime.now(timezone.utc)
    version = version or new_version(now)
    lo = datetime.combine(settings.retrain.history_start, datetime.min.time(), tzinfo=timezone.utc)
    hi = now.replace(minute=0, second=0, microsecond=0)
    try:
        async with AsyncSessionLocal() as session:
            locations = {loc.code: loc for loc in await load_locations(session)}
            if location_code not in locations:
                raise SystemExit(f"eşlemeli aktif lokasyon değil: {location_code}")
            loc = locations[location_code]
            speed = await td.load_series(session, loc.id, lo, hi)
        if speed.empty:
            raise SystemExit(f"{location_code}: tkm_segment ölçümü yok")
        end = speed.index.max() + td.HOUR
        grid = td.hourly_grid(speed.index.min(), end)
        y = speed.reindex(grid)
        cache_dir = Path(settings.segment_forecast.tmp_dir) / "weather_cache"
        today = pd.Timestamp(hi).tz_convert("Europe/Istanbul").date()
        weather, missing = td.weather_frame(loc.lat, loc.lon, grid, today, cache_dir)
        y = td.full_days_only(y)
        fe = td.fit_state(y)
        X, target = td.build_features(y, weather, td.Calendar.of(grid), fe).samples(grid[0], end)
        logger.info(f"{location_code}: {td.history_days(speed)} gün geçmiş, {len(X)} örnek "
                    f"({X.index.min()} → {X.index.max()}), havası eksik {missing} saat")
        model = ModelFactory.create(model_name, version)
        if model_name == "lightgbm":
            model.train(X, target, holdout=0)
        else:
            model.train(X, target)
        files = save_version(model, fe, settings.app.models_dir, location_code, version)
        logger.info(f"Model kaydedildi: {files[0]}")
        if register_db:
            metrics = {"source": SOURCE_TKM, "kind": model_name, "manual": True, "train_from": str(X.index.min()),
                       "train_to": str(end), "train_samples": len(X), "history_days": td.history_days(speed)}
            async with AsyncSessionLocal() as session:
                repo = ModelRegistryRepository(session, model_name)
                await repo.register(loc.id, location_code, version, metrics, trained_at=now)
                if activate:
                    await repo.activate(loc.id, version)
                await session.commit()
            logger.info(f"model_registry: {location_code}@{version} {'aktif' if activate else 'pasif'}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Trafik tahmin modeli egitimi")
    parser.add_argument("--source", choices=("db", "csv"), default="db",
                        help="db: tkm_segment ölçümleri (varsayılan); csv: 2025 dedektör CSV'si")
    parser.add_argument("--model", default="lightgbm", choices=ModelFactory.available_models(),
                        help="Model tipi")
    parser.add_argument("--version", default=None,
                        help="Model versiyonu (csv: varsayılan 1.0.0; db: YYYY.MM.DD.HHMM)")
    parser.add_argument("--location", default="FSM_AVRUPA", help="Lokasyon kodu")
    parser.add_argument("--csv-path", default=DEFAULT_CSV, help="CSV dosya yolu (--source csv)")
    parser.add_argument("--no-db", action="store_true", help="DB kaydini atla")
    parser.add_argument("--activate", action="store_true", help="(--source db) yeni sürümü aktif yap")
    args = parser.parse_args()

    if args.source == "csv":
        asyncio.run(main(args.model, args.version or "1.0.0", args.location, args.csv_path, not args.no_db))
    else:
        asyncio.run(main_db(args.model, args.version, args.location, not args.no_db, args.activate))
