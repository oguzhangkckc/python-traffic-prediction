"""
Ensemble Model Adaptoru — Birden fazla modelin agirlikli ortalamasini kullanir.
Varsayilan: LightGBM(%50) + XGBoost(%30) + RandomForest(%20)
"""

from __future__ import annotations

import json
import os

try:
    import pandas as pd
except ImportError:
    pd = None

from src.core.exceptions import ModelNotFoundError, ModelNotTrainedError
from src.core.interfaces import ITrafficModel


class EnsembleTrafficModel(ITrafficModel):
    """Agirlikli ensemble model."""

    def __init__(
        self,
        sub_models: list[ITrafficModel] | None = None,
        weights: list[float] | None = None,
        version: str = "1.0.0",
    ) -> None:
        self._version = version
        self._is_trained = False
        self._metrics: dict[str, float] = {}
        self._sub_models = sub_models or []
        self._weights = weights or [1.0 / len(self._sub_models)] * len(self._sub_models) if self._sub_models else []

    @property
    def name(self) -> str:
        return "ensemble"

    @property
    def version(self) -> str:
        return self._version

    def train(self, features: "pd.DataFrame", target: "pd.Series") -> None:
        from sklearn.metrics import mean_absolute_error, root_mean_squared_error, r2_score
        from sklearn.model_selection import train_test_split

        X_train, X_val, y_train, y_val = train_test_split(
            features, target, test_size=0.2, shuffle=False
        )

        for model in self._sub_models:
            model.train(features, target)

        self._is_trained = True

        # Ensemble tahminini val seti uzerinde hesapla
        import numpy as np

        preds_list = [m.predict(X_val) for m in self._sub_models]
        ensemble_pred = np.average(preds_list, axis=0, weights=self._weights)

        self._metrics = {
            "rmse": float(root_mean_squared_error(y_val, ensemble_pred)),
            "mae": float(mean_absolute_error(y_val, ensemble_pred)),
            "r2": float(r2_score(y_val, ensemble_pred)),
        }

    def predict(self, features: "pd.DataFrame") -> list[float]:
        if not self._is_trained:
            raise ModelNotTrainedError(f"{self.name} v{self.version}")

        import numpy as np

        preds_list = [m.predict(features) for m in self._sub_models]
        ensemble_pred = np.average(preds_list, axis=0, weights=self._weights)
        return ensemble_pred.tolist()

    def save(self, path: str) -> None:
        """Her alt modeli ve metadata'yi bir dizine kaydeder."""
        if not self._is_trained:
            raise ModelNotTrainedError(self.name)

        os.makedirs(path, exist_ok=True)

        for i, model in enumerate(self._sub_models):
            model_path = os.path.join(path, f"sub_{i}_{model.name}")
            model.save(model_path)

        meta = {
            "weights": self._weights,
            "sub_models": [{"name": m.name, "version": m.version, "index": i} for i, m in enumerate(self._sub_models)],
        }
        with open(os.path.join(path, "ensemble_meta.json"), "w") as f:
            json.dump(meta, f, indent=2)

    def load(self, path: str) -> None:
        """Alt modelleri ve metadata'yi yukler."""
        if not os.path.exists(path):
            raise ModelNotFoundError(path)

        meta_path = os.path.join(path, "ensemble_meta.json")
        with open(meta_path) as f:
            meta = json.load(f)

        self._weights = meta["weights"]

        from src.models.model_factory import ModelFactory

        self._sub_models = []
        for info in meta["sub_models"]:
            model = ModelFactory.create(info["name"], info["version"])
            model_path = os.path.join(path, f"sub_{info['index']}_{info['name']}")
            model.load(model_path)
            self._sub_models.append(model)

        self._is_trained = True

    def get_metrics(self) -> dict[str, float]:
        return self._metrics
