"""
LightGBM Model Adaptoru — ITrafficModel interface'ini uygular.
Notebook analizlerinde en iyi performans: RMSE=8.02, R2=0.928
"""

from __future__ import annotations

import os

try:
    import joblib
    import pandas as pd
    from lightgbm import LGBMRegressor
except ImportError:
    LGBMRegressor = None

from src.core.exceptions import ModelNotFoundError, ModelNotTrainedError
from src.core.interfaces import ITrafficModel


class LightGBMTrafficModel(ITrafficModel):
    """LightGBM ile trafik hizi tahmini."""

    def __init__(self, version: str = "1.0.0") -> None:
        self._version = version
        self._is_trained = False
        self._metrics: dict[str, float] = {}

        if LGBMRegressor is None:
            raise ImportError("lightgbm package is required for LightGBMTrafficModel.")

        self._model = LGBMRegressor(
            n_estimators=1200,
            learning_rate=0.03,
            max_depth=8,
            subsample=0.8,
            colsample_bytree=0.8,
            reg_lambda=1.0,
            random_state=42,
            verbose=-1,
        )

    @property
    def name(self) -> str:
        return "lightgbm"

    @property
    def version(self) -> str:
        return self._version

    def train(self, features: "pd.DataFrame", target: "pd.Series", holdout: float = 0.2) -> None:
        """holdout: sondaki bu oran fit'e girmez, yalnız metrik için ayrılır; 0 → tüm veriyle fit."""
        from sklearn.metrics import mean_absolute_error, root_mean_squared_error, r2_score
        from sklearn.model_selection import train_test_split

        if holdout <= 0:
            self._model.fit(features, target)
            self._is_trained = True
            self._metrics = {}
            return

        X_train, X_val, y_train, y_val = train_test_split(
            features, target, test_size=holdout, shuffle=False
        )

        self._model.fit(
            X_train,
            y_train,
            eval_set=[(X_val, y_val)],
            callbacks=[],
        )
        self._is_trained = True

        y_pred = self._model.predict(X_val)
        self._metrics = {
            "rmse": float(root_mean_squared_error(y_val, y_pred)),
            "mae": float(mean_absolute_error(y_val, y_pred)),
            "r2": float(r2_score(y_val, y_pred)),
        }

    def predict(self, features: "pd.DataFrame") -> list[float]:
        if not self._is_trained:
            raise ModelNotTrainedError(f"{self.name} v{self.version}")
        preds = self._model.predict(features)
        return preds.tolist()

    def save(self, path: str) -> None:
        if not self._is_trained:
            raise ModelNotTrainedError(self.name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        joblib.dump(self._model, path)

    def load(self, path: str) -> None:
        if not os.path.exists(path):
            raise ModelNotFoundError(path)
        self._model = joblib.load(path)
        self._is_trained = True

    def get_metrics(self) -> dict[str, float]:
        return self._metrics
