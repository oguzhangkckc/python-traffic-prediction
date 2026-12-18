"""Mevsimsel profil — ITrafficModel olarak sunulabilen (yerel saat × haftanın günü) ortalama tablosu.

Tahmin yalnız takvim özelliklerinden: saat ve gün hour_sin/cos ile dow_sin/cos'tan geri çözülür, TATİL=1
(resmi tatil ∪ arife, holiday_calendar.is_holiday) Pazar sayılır. Lag/rolling/hava yok sayılır. Eğitim de aynı
eşlemeyle gruplar; retrain backtest'i de bu sınıfı recursive_forecast'tan geçirir, yani ölçülen = sunulan.
"""

from __future__ import annotations

import os
from typing import Any

import joblib
import numpy as np
import pandas as pd

from src.core.exceptions import ModelNotFoundError, ModelNotTrainedError
from src.core.interfaces import ITrafficModel

HOURS = 24
DAYS = 7
SUNDAY = 6


def _decode(sin: np.ndarray, cos: np.ndarray, period: int) -> np.ndarray:
    angle = np.mod(np.arctan2(sin, cos), 2 * np.pi)
    return np.rint(angle * period / (2 * np.pi)).astype(int) % period


def slots(features: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """(yerel saat, etkin gün): tatil/arife → Pazar."""
    hour = _decode(features["hour_sin"].to_numpy(float), features["hour_cos"].to_numpy(float), HOURS)
    dow = _decode(features["dow_sin"].to_numpy(float), features["dow_cos"].to_numpy(float), DAYS)
    holiday = features["TATİL"].to_numpy(float) >= 0.5
    return hour, np.where(holiday, SUNDAY, dow)


class ProfileTrafficModel(ITrafficModel):
    def __init__(self, version: str = "1.0.0") -> None:
        self._version = version
        self._table: np.ndarray | None = None
        self._global_mean = float("nan")
        self.info: dict[str, Any] = {}

    @property
    def name(self) -> str:
        return "profile"

    @property
    def version(self) -> str:
        return self._version

    @property
    def table(self) -> np.ndarray:
        if self._table is None:
            raise ModelNotTrainedError(f"{self.name} v{self.version}")
        return self._table

    def train(self, features: pd.DataFrame, target: pd.Series, holdout: float = 0.0) -> None:
        y = np.asarray(target, dtype=float)
        ok = np.isfinite(y)
        if not ok.any():
            raise ValueError("profil için ölçülmüş saat yok")
        hour, dow = slots(features)
        sums = np.zeros((HOURS, DAYS))
        counts = np.zeros((HOURS, DAYS))
        np.add.at(sums, (hour[ok], dow[ok]), y[ok])
        np.add.at(counts, (hour[ok], dow[ok]), 1)
        self._global_mean = float(y[ok].mean())
        with np.errstate(invalid="ignore", divide="ignore"):
            table = sums / counts
        self._table = np.where(counts > 0, table, self._global_mean)

    def predict(self, features: pd.DataFrame) -> list[float]:
        hour, dow = slots(features)
        return self.table[hour, dow].tolist()

    def save(self, path: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        joblib.dump({"table": self.table.tolist(), "global_mean": self._global_mean,
                     "version": self._version, "info": self.info}, path)

    def load(self, path: str) -> None:
        if not os.path.exists(path):
            raise ModelNotFoundError(path)
        state = joblib.load(path)
        self._table = np.asarray(state["table"], dtype=float)
        self._global_mean = float(state["global_mean"])
        self.info = dict(state.get("info") or {})

    def get_metrics(self) -> dict[str, float]:
        return {}
