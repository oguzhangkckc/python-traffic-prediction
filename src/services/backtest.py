"""Şampiyon/challenger backtest'i (Faz 5.3): canlıdaki özyinelemeli tahminin vektörel kopyası ve terfi kuralı.

Canlı (PredictionService, saat c'nin :07'si): geçmiş = [c-168, c-1] ölçümleri, ilk adım c (son gerçek c-1),
ufuk h'nin hedefi c+h; her adımın tahmini max(0, ŷ) olarak geçmişe eklenir, eksik geçmiş saati modelin
seasonal_mean'i. Burada aynı hesap, c-1'in ölçümü olan tüm başlangıç saatleri için toplu yapılır
(make_prediction_row ile eşdeğerliği tests/unit/test_backtest.py doğrular). Hava canlıdaki tahmin değil
arşivdeki gerçekleşen değer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from src.data.preprocessors.feature_engineer import TrafficFeatureEngineer
from src.services.training_data import FEATURE_COLS, LAGS, WINDOWS, Calendar, seasonal_table

HISTORY = 168
STEPS = 25
SCORE_HORIZONS = (1, 24)


@dataclass(frozen=True)
class Scores:
    mae1: float
    mae24: float
    n1: int
    n24: int

    @property
    def score(self) -> float:
        return (self.mae1 + self.mae24) / 2

    def as_dict(self) -> dict[str, float | int]:
        return {"mae1": round(self.mae1, 3), "mae24": round(self.mae24, 3), "n1": self.n1, "n24": self.n24,
                "score": round(self.score, 3)}


@dataclass(frozen=True)
class Window:
    """Backtest penceresi: başlangıç saatleri ve 1/24 sa hedeflerinin gerçek değerleri (ızgara konumuyla)."""

    positions: np.ndarray     # başlangıç saati c'nin ızgaradaki konumu
    actual: dict[int, np.ndarray]   # ufuk → c+h'nin ölçümü (yoksa ya da pencere dışında NaN)

    @property
    def size(self) -> int:
        return len(self.positions)


def backtest_window(speed: pd.Series, lo: pd.Timestamp, hi: pd.Timestamp) -> Window:
    """speed tam ızgarada (eksik NaN) ve hi + 24 sa'ye kadar uzanır. c ∈ [lo, hi), c-1 ölçülmüş,
    c-168 ızgarada; hedef c+h < hi ise ve ölçülmüşse sayılır."""
    index = speed.index
    y = speed.to_numpy(dtype=float)
    pos = np.flatnonzero((index >= lo) & (index < hi))
    pos = pos[(pos >= HISTORY) & (pos + STEPS - 1 < len(y))]
    pos = pos[~np.isnan(y[pos - 1])]
    actual = {}
    for h in SCORE_HORIZONS:
        target = y[pos + h].copy()
        target[index[pos + h] >= hi] = np.nan
        actual[h] = target
    return Window(pos, actual)


def recursive_forecast(model: Any, fe: TrafficFeatureEngineer, speed: pd.Series, weather: pd.DataFrame,
                       calendar: Calendar, window: Window) -> np.ndarray:
    """(başlangıç sayısı, STEPS): adım s = hedef c+s için canlıdaki tahmin."""
    n = window.size
    if n == 0:
        return np.empty((0, STEPS))
    y = speed.to_numpy(dtype=float)
    seasonal = seasonal_table(fe)[calendar.hour, calendar.dow]
    known = np.where(np.isnan(y), seasonal, y)
    pos = window.positions
    hist = np.empty((n, HISTORY + STEPS), dtype=float)
    hist[:, :HISTORY] = known[pos[:, None] + np.arange(-HISTORY, 0)]

    cal = calendar.features
    rain = weather["RAIN_MM"].to_numpy(dtype=float)
    snow = weather["SNOWFALL_CM"].to_numpy(dtype=float)
    for step in range(STEPS):
        col = HISTORY + step
        at = pos + step
        X = cal.iloc[at].reset_index(drop=True)
        X["RAIN_MM"] = rain[at]
        X["SNOWFALL_CM"] = snow[at]
        for lag in LAGS:
            X[f"GIDISHIZ_lag_{lag}"] = hist[:, col - lag]
        for w in WINDOWS:
            X[f"GIDISHIZ_roll{w}"] = hist[:, col - w:col].mean(axis=1)
        hist[:, col] = np.maximum(0.0, np.asarray(model.predict(X[FEATURE_COLS]), dtype=float))
    return hist[:, HISTORY:]


def _mae(pred: np.ndarray, actual: np.ndarray) -> tuple[float, int]:
    ok = ~np.isnan(actual)
    n = int(ok.sum())
    return (float(np.abs(pred[ok] - actual[ok]).mean()) if n else float("nan")), n


def score(forecast: np.ndarray, window: Window) -> Scores:
    mae1, n1 = _mae(forecast[:, 1], window.actual[1])
    mae24, n24 = _mae(forecast[:, 24], window.actual[24])
    return Scores(mae1, mae24, n1, n24)


def profile_forecast(profile: TrafficFeatureEngineer, calendar: Calendar, window: Window) -> np.ndarray:
    """Mevsimsel profil: hedef saatin (yerel saat, gün) ortalaması; yalnız skorlanan adımlar dolu."""
    table = seasonal_table(profile)
    out = np.full((window.size, STEPS), np.nan)
    for h in SCORE_HORIZONS:
        at = window.positions + h
        out[:, h] = table[calendar.hour[at], calendar.dow[at]]
    return out


@dataclass(frozen=True)
class Decision:
    promote: bool
    reason: str


def decide(challenger: Scores, champion: Scores | None, profile: Scores, min_improvement: float,
           swap_suspect: bool = False) -> Decision:
    """Terfi: şampiyondan ≥ min_improvement iyi (1 ve 24 sa MAE ortalaması) VE iki ufukta da profilden iyi;
    takas şüphesi olan çiftte hiçbir zaman."""
    if swap_suspect:
        return Decision(False, "yön takası şüphesi (dedektör profili) — terfi yok")
    if not (np.isfinite(challenger.mae1) and np.isfinite(challenger.mae24)):
        return Decision(False, "backtest'te ölçülebilir hedef yok")
    if not (challenger.mae1 < profile.mae1 and challenger.mae24 < profile.mae24):
        return Decision(False, f"mevsimsel profilden iyi değil (1 sa {challenger.mae1:.2f} / {profile.mae1:.2f}, "
                               f"24 sa {challenger.mae24:.2f} / {profile.mae24:.2f})")
    if champion is not None and np.isfinite(champion.score):
        gain = 1 - challenger.score / champion.score if champion.score > 0 else 0.0
        if challenger.score > (1 - min_improvement) * champion.score or champion.score <= 0:
            return Decision(False, f"şampiyondan yeterince iyi değil (skor {challenger.score:.2f} / "
                                   f"{champion.score:.2f}, kazanç %{gain * 100:.1f} < %{min_improvement * 100:.0f})")
        return Decision(True, f"şampiyondan %{gain * 100:.1f} iyi (skor {challenger.score:.2f} / "
                              f"{champion.score:.2f}) ve profilden iyi")
    return Decision(True, "şampiyon değerlendirilemedi; profilden iyi")
