"""
Model Factory — Registry Pattern ile model olusturma.
Kullanim: model = ModelFactory.create("lightgbm", version="1.0.0")
"""

from __future__ import annotations

from src.core.interfaces import ITrafficModel


class ModelFactory:
    """Model adi ile ITrafficModel instance olusturur."""

    _registry: dict[str, type] = {}

    @classmethod
    def register(cls, name: str, model_class: type) -> None:
        cls._registry[name] = model_class

    @classmethod
    def create(cls, name: str, version: str = "1.0.0", **kwargs) -> ITrafficModel:
        if name not in cls._registry:
            raise ValueError(
                f"Bilinmeyen model: '{name}'. Mevcut modeller: {list(cls._registry.keys())}"
            )
        return cls._registry[name](version=version, **kwargs)

    @classmethod
    def available_models(cls) -> list[str]:
        return list(cls._registry.keys())


def _register_defaults() -> None:
    """Tum varsayilan modelleri kaydet."""
    from src.models.catboost_model import CatBoostTrafficModel
    from src.models.lightgbm_model import LightGBMTrafficModel
    from src.models.random_forest_model import RandomForestTrafficModel
    from src.models.xgboost_model import XGBoostTrafficModel

    ModelFactory.register("catboost", CatBoostTrafficModel)
    ModelFactory.register("lightgbm", LightGBMTrafficModel)
    ModelFactory.register("xgboost", XGBoostTrafficModel)
    ModelFactory.register("random_forest", RandomForestTrafficModel)
    # Ensemble ayri handle edilir cunku sub_models parametresi gerekir


_register_defaults()
