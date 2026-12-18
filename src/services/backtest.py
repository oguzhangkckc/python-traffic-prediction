"""Şampiyon/challenger/profil backtest'i (Faz 5.3, 5b): canlıdaki özyinelemeli tahminin vektörel kopyası ve
en iyi tahminci kuralı (decide_best).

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

    def subset(self, keep: np.ndarray) -> Window:
        return Window(self.positions[keep], {h: a[keep] for h, a in self.actual.items()})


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


CHAMPION, CHALLENGER, PROFILE = "champion", "challenger", "profile"
LABELS = {CHAMPION: "şampiyon", CHALLENGER: "challenger", PROFILE: "profil"}


@dataclass(frozen=True)
class Decision:
    winner: str | None      # canlıya alınacak yeni aday (challenger | profile); None → şampiyon kalır
    reason: str

    @property
    def promote(self) -> bool:
        return self.winner is not None


def _fmt(s: Scores) -> str:
    return f"{s.score:.2f} ({s.mae1:.2f}/{s.mae24:.2f})"


def _gain(new: Scores, old: Scores) -> float:
    return 1 - new.score / old.score if old.score > 0 else 0.0


def _beats(new: Scores, old: Scores, min_improvement: float) -> bool:
    return old.score > 0 and new.score <= (1 - min_improvement) * old.score


def _new_candidate(challenger: Scores | None, profile: Scores | None,
                   min_improvement: float) -> tuple[str | None, str]:
    """Challenger, profili min_improvement kadar geçemiyorsa profil: aynı isabette daha basit ve kendi
    tahminini geri beslemeyen model tercih edilir."""
    if challenger is None or profile is None:
        only = CHALLENGER if challenger is not None else PROFILE if profile is not None else None
        return only, "tek ölçülebilir yeni aday"
    pct = f"%{_gain(challenger, profile) * 100:.1f}"
    if _beats(challenger, profile, min_improvement):
        return CHALLENGER, f"profilden {pct} iyi: {_fmt(profile)}"
    if challenger.score > profile.score:
        return PROFILE, f"challenger {_fmt(challenger)}"
    return PROFILE, (f"challenger {_fmt(challenger)} profilden yalnız {pct} iyi "
                     f"< %{min_improvement * 100:.0f} → profil")


def decide_best(candidates: dict[str, Scores | None], min_improvement: float, *, swap_suspect: bool = False,
                leak_free: bool = True) -> Decision:
    """Adaylar {champion, challenger, profile} aynı başlangıç saatlerinde skorlanmış olmalı. Yeni aday
    challenger ile profilden seçilir (_new_candidate); şampiyondan en az min_improvement iyiyse terfi eder.
    Şampiyon yoksa ya da ölçülemiyorsa yeni aday alınır (kalacak bir şampiyon yok)."""
    if swap_suspect:
        return Decision(None, "yön takası şüphesi (dedektör profili) — yeni aday terfi etmez")
    if not leak_free:
        return Decision(None, "şampiyon sızıntısız değerlendirilemedi")
    finite = {k: s for k, s in candidates.items() if s is not None and np.isfinite(s.score)}
    new, why = _new_candidate(finite.get(CHALLENGER), finite.get(PROFILE), min_improvement)
    champ = finite.get(CHAMPION)
    if new is None:
        if champ is None:
            return Decision(None, "backtest'te ölçülebilir hedef yok")
        return Decision(None, f"ölçülebilir yeni aday yok; şampiyon kalır (skor {_fmt(champ)})")
    win, label = finite[new], LABELS[new]
    if champ is None:
        return Decision(new, f"şampiyon ölçülemedi; {label} alınır (skor {_fmt(win)}; {why})")
    pct = f"%{_gain(win, champ) * 100:.1f}"
    if _beats(win, champ, min_improvement):
        return Decision(new, f"{label} şampiyondan {pct} iyi (skor {_fmt(win)}, şampiyon {_fmt(champ)}; {why})")
    if win.score >= champ.score:
        return Decision(None, f"şampiyon en iyi (skor {_fmt(champ)}; yeni aday {label} {_fmt(win)}; {why})")
    return Decision(None, f"yeni aday {label} ({_fmt(win)}) şampiyondan yeterince iyi değil ({_fmt(champ)}, "
                          f"kazanç {pct} < %{min_improvement * 100:.0f}; {why})")
