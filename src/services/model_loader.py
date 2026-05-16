"""
Per-location model + feature engineer yükleyici.

Her lokasyonun kendi joblib dosyası vardır:
    models_saved/<model_name>/<model_name>_<LOCATION_CODE>_<version>.<ext>
    models_saved/<model_name>/<model_name>_<LOCATION_CODE>_<version>_features.joblib

Lazy load + process-level dict cache; aynı lokasyon ikinci çağrıda diskten okumaz.
"""

from __future__ import annotations

import glob
import logging
import re
from pathlib import Path

from config.settings import get_settings
from src.core.interfaces import ITrafficModel
from src.data.preprocessors.feature_engineer import TrafficFeatureEngineer
from src.models.model_factory import ModelFactory

logger = logging.getLogger(__name__)

_model_cache: dict[str, ITrafficModel] = {}
_fe_cache: dict[str, TrafficFeatureEngineer] = {}


def _matches_location(file_name: str, model_name: str, location_code: str) -> bool:
    """`<model_name>_<location_code>_<version>(.<ext>|_features.joblib)` mı?

    Sadece glob kullansak KUMKAPI prefix'i KUMKAPI_DONUS ile çakışır;
    regex ile version'ın rakamla başladığını şart koşarız.
    """
    pattern = rf"^{re.escape(model_name)}_{re.escape(location_code)}_\d[\w.]*$"
    base = Path(file_name).name
    stem = base.replace("_features.joblib", "").rsplit(".", 1)[0]
    return re.match(pattern, stem) is not None


def load_model_for_location(
    location_code: str,
) -> tuple[ITrafficModel, TrafficFeatureEngineer]:
    """`location_code` için (model, feature_engineer) döner. Yoksa FileNotFoundError."""
    cached_model = _model_cache.get(location_code)
    cached_fe = _fe_cache.get(location_code)
    if cached_model is not None and cached_fe is not None:
        return cached_model, cached_fe

    settings = get_settings()
    model_name = settings.prediction.default_model
    models_dir = Path(settings.app.models_dir)
    model_dir = models_dir / model_name

    all_files = sorted(glob.glob(str(model_dir / f"{model_name}_*")), reverse=True)
    artifact_candidates = [
        f for f in all_files
        if "_features.joblib" not in f and _matches_location(f, model_name, location_code)
    ]
    if not artifact_candidates:
        raise FileNotFoundError(
            f"{model_name} artifact bulunamadı: {location_code} (dir={model_dir})"
        )

    model = ModelFactory.create(model_name)
    model.load(artifact_candidates[0])
    logger.info(f"[{location_code}] model yüklendi: {artifact_candidates[0]}")

    fe = TrafficFeatureEngineer()
    fe_candidates = [
        f for f in all_files
        if f.endswith("_features.joblib") and _matches_location(f, model_name, location_code)
    ]
    if fe_candidates:
        fe.load_state(fe_candidates[0])
        logger.info(f"[{location_code}] feature engineer state yüklendi: {fe_candidates[0]}")
    else:
        logger.warning(
            f"[{location_code}] feature engineer state yok, varsayılan state kullanılacak"
        )

    _model_cache[location_code] = model
    _fe_cache[location_code] = fe
    return model, fe


def clear_cache() -> None:
    """Test / hot-reload için cache'i temizle."""
    _model_cache.clear()
    _fe_cache.clear()
