"""
Per-location model + feature engineer yükleyici.

Dosya düzeni ve kök sırası (MODELS_DIR → imajdaki models_saved/) src/services/model_store.py'de.
Hangi sürüm: çağıran registry'deki aktif sürümü (ActiveModel) verirse o; vermezse ya da aktif satır yoksa
ilk kökteki en yeni dosya (prod'da registry boşken imajdaki 1.0.0). Aktif sürüm profil türündeyse
(metrics.kind = profile) ProfileTrafficModel döner; PredictionService ikisini aynı arayüzle kullanır.

Process cache'i lokasyon başına çözülen dosya yolunu tutar; her çağrıda yol yeniden çözülür ve değiştiyse
(terfi, rollback) model yeniden yüklenir — restart gerekmez.
"""

from __future__ import annotations

import logging
from pathlib import Path

from config.settings import get_settings
from src.core.interfaces import ITrafficModel
from src.data.preprocessors.feature_engineer import TrafficFeatureEngineer
from src.models.model_factory import ModelFactory
from src.models.profile_model import ProfileTrafficModel
from src.services.model_store import (
    KIND_PROFILE,
    ActiveModel,
    features_path_for,
    is_profile_artifact,
    model_roots,
    resolve_artifact,
    version_of,
)

logger = logging.getLogger(__name__)

_cache: dict[str, tuple[Path, ITrafficModel, TrafficFeatureEngineer]] = {}


def load_model_for_location(
    location_code: str, active: ActiveModel | None = None,
) -> tuple[ITrafficModel, TrafficFeatureEngineer]:
    """`location_code` için (model, feature_engineer). Dosya yoksa FileNotFoundError."""
    settings = get_settings()
    model_name = settings.prediction.default_model
    roots = model_roots(settings.app.models_dir)
    path = resolve_artifact(roots, model_name, location_code, active)
    if path is None:
        raise FileNotFoundError(
            f"{model_name} artifact bulunamadı: {location_code} ({', '.join(str(r) for r in roots)})"
        )
    cached = _cache.get(location_code)
    if cached is not None and cached[0] == path:
        return cached[1], cached[2]

    if is_profile_artifact(path):
        model: ITrafficModel = ProfileTrafficModel(
            version=version_of(path.name, model_name, location_code, KIND_PROFILE) or "1.0.0")
    else:
        model = ModelFactory.create(model_name, version=version_of(path.name, model_name, location_code) or "1.0.0")
    model.load(str(path))
    fe = TrafficFeatureEngineer()
    fe_path = features_path_for(path, model_name)
    if fe_path.is_file():
        fe.load_state(str(fe_path))
    else:
        logger.warning("[%s] feature engineer state yok (%s), varsayılan state kullanılacak", location_code, fe_path)
    if cached is not None:
        logger.info("[%s] model sürümü değişti: %s → %s", location_code, cached[0].name, path.name)
    else:
        logger.info("[%s] model yüklendi: %s", location_code, path)
    _cache[location_code] = (path, model, fe)
    return model, fe


def clear_cache() -> None:
    """Test / hot-reload için cache'i temizle."""
    _cache.clear()
