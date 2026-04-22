"""
CatBoost Model Adaptörü — ITrafficModel interface'ini uygular.
Strategy Pattern üzerinden model yönetimi.
"""

from __future__ import annotations

import os

try:
    import pandas as pd
    from catboost import CatBoostRegressor
except ImportError:
    CatBoostRegressor = None

from src.core.exceptions import ModelNotFoundError, ModelNotTrainedError
from src.core.interfaces import ITrafficModel


class CatBoostTrafficModel(ITrafficModel):
    """
    CatBoost modeli kullanılarak trafik yoğunluğu tahmini yapar.
    """

    def __init__(self, version: str = "1.0.0") -> None:
        self._version = version
        self._is_trained = False
        self._metrics: dict[str, float] = {}

        if CatBoostRegressor is None:
            raise ImportError("catboost package is required for CatBoostTrafficModel.")

        self._model = CatBoostRegressor(
            iterations=1000,
            learning_rate=0.03,
            depth=6,
            loss_function="RMSE",
            verbose=False,
            random_seed=42,
        )

    @property
    def name(self) -> str:
        return "catboost"

    @property
    def version(self) -> str:
        return self._version

    def train(self, features: "pd.DataFrame", target: "pd.Series") -> None:
        """
        Modeli eğitir.
        Gerçek uygulamada çapraz doğrulama (cross-validation) ve early-stopping burada yapılır.
        """
        # Eğitim setini parçala (örnek %80 / %20)
        from sklearn.model_selection import train_test_split
        from sklearn.metrics import root_mean_squared_error, mean_absolute_error, r2_score

        X_train, X_val, y_train, y_val = train_test_split(
            features, target, test_size=0.2, shuffle=False
        )

        self._model.fit(
            X_train, y_train,
            eval_set=(X_val, y_val),
            early_stopping_rounds=50,
            verbose=False,
        )
        self._is_trained = True

        # Metrikleri kaydet
        y_pred = self._model.predict(X_val)
        self._metrics = {
            "rmse": float(root_mean_squared_error(y_val, y_pred)),
            "mae": float(mean_absolute_error(y_val, y_pred)),
            "r2": float(r2_score(y_val, y_pred)),
        }

    def predict(self, features: "pd.DataFrame") -> list[float]:
        """Eğitilmiş model üzerinden tahmin sonuçları döndürür."""
        if not self._is_trained:
            raise ModelNotTrainedError(f"{self.name} v{self.version}")

        preds = self._model.predict(features)
        return preds.tolist()

    def save(self, path: str) -> None:
        """Modeli diske kaydeder (.cbm)."""
        if not self._is_trained:
            raise ModelNotTrainedError(self.name)
            
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._model.save_model(path)

    def load(self, path: str) -> None:
        """Eğitilmiş modeli .cbm dosyasından yükler."""
        if not os.path.exists(path):
            raise ModelNotFoundError(path)
            
        self._model.load_model(path)
        self._is_trained = True

    def get_metrics(self) -> dict[str, float]:
        """Son eğitim metriklerini döner."""
        return self._metrics
