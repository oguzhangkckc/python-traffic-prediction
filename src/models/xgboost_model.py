"""
XGBoost Model Adaptoru — ITrafficModel interface'ini uygular.
"""

from __future__ import annotations

import os

try:
    import pandas as pd
    from xgboost import XGBRegressor
except ImportError:
    XGBRegressor = None

from src.core.exceptions import ModelNotFoundError, ModelNotTrainedError
from src.core.interfaces import ITrafficModel


class XGBoostTrafficModel(ITrafficModel):
    """XGBoost ile trafik hizi tahmini."""

    def __init__(self, version: str = "1.0.0") -> None:
        self._version = version
        self._is_trained = False
        self._metrics: dict[str, float] = {}

        if XGBRegressor is None:
            raise ImportError("xgboost package is required for XGBoostTrafficModel.")

        self._model = XGBRegressor(
            n_estimators=1200,
            learning_rate=0.03,
            max_depth=8,
            subsample=0.8,
            colsample_bytree=0.8,
            reg_lambda=1.0,
            random_state=42,
            verbosity=0,
        )

    @property
    def name(self) -> str:
        return "xgboost"

    @property
    def version(self) -> str:
        return self._version

    def train(self, features: "pd.DataFrame", target: "pd.Series") -> None:
        from sklearn.metrics import mean_absolute_error, root_mean_squared_error, r2_score
        from sklearn.model_selection import train_test_split

        X_train, X_val, y_train, y_val = train_test_split(
            features, target, test_size=0.2, shuffle=False
        )

        self._model.fit(
            X_train,
            y_train,
            eval_set=[(X_val, y_val)],
            verbose=False,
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
        self._model.save_model(path)

    def load(self, path: str) -> None:
        if not os.path.exists(path):
            raise ModelNotFoundError(path)
        self._model.load_model(path)
        self._is_trained = True

    def get_metrics(self) -> dict[str, float]:
        return self._metrics
