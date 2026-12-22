"""
Özellik üretimi — eğitim ve canlı tahmin AYNI kodu kullanır (train/serve simetrisi).

Bir örnek = (segment s, origin bin o, ufuk k):
    origin bin o : son TAMAMLANMIŞ 15 dk'lık bin; o anına kadarki veri bilinir.
    hedef        : o + k bin'indeki oran (hız / serbest akış hızı).
Tüm özellikler yalnızca ≤ o zamanlı veriden üretilir (testlerde sızıntı kontrolü var);
takvim ve profil özellikleri hedef zamanına aittir (bunlar önceden bilinir).

Model hedefi profilden sapmadır: y = oran(o+k) − profil(o+k). Tahmin = profil + ŷ.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass

import numpy as np
import scipy.sparse as sp

from src.segment_forecast.graph import SegmentGraph
from src.segment_forecast.profile import ProfileBank

CALENDAR_FEATURES = [
    "slot_t", "tod_sin_t", "tod_cos_t", "dow_t", "dowraw_t", "daytype_t", "hol_t", "half_t", "slot_o",
]
PROFILE_FEATURES = ["prof_t", "prof_dt_t", "prof_o", "prof_delta", "prof_amp"]
CURRENT_FEATURES = [
    "r0", "r1", "r2", "r3", "r_mean_1h", "r_min_1h", "r_max_1h", "r_mean_3h", "nvalid_1h", "cc0", "r_trend_1h",
]
ANOMALY_FEATURES = ["a0", "a1", "a_mean_1h", "a_mean_3h", "a_mean_24h", "a_day_t", "a_week_t", "r_day_t", "r_week_t"]
SPATIAL_FEATURES = ["down_a0", "up_a0", "down2_a0", "near_a0", "dist_a0", "city_a0", "city_trend_1h", "down_r0"]
STATIC_FEATURES = ["ff", "mean_ratio", "std_ratio", "length_m", "district_id", "n_down", "n_up"]
WEATHER_FEATURES = ["rain_t", "rain_o", "snow_t"]
CATEGORICAL_FEATURES = ["district_id"]


def feature_names(use_weather: bool) -> list[str]:
    names = (CALENDAR_FEATURES + PROFILE_FEATURES + CURRENT_FEATURES + ANOMALY_FEATURES
             + SPATIAL_FEATURES + STATIC_FEATURES)
    return names + WEATHER_FEATURES if use_weather else names


@dataclass
class SegmentStatics:
    ff: np.ndarray            # (S,)
    mean_ratio: np.ndarray
    std_ratio: np.ndarray
    length_m: np.ndarray
    district_id: np.ndarray   # (S,) int16
    thresholds: np.ndarray    # (S, 3)


def _nanmean_rows(stack: np.ndarray) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmean(stack, axis=1).astype(np.float32)


class FeatureContext:
    """Bir panel için özellik üretiminde gereken ön hesaplanmış matrisler."""

    def __init__(
        self,
        ratio: np.ndarray,                 # (S, T) float32
        cc: np.ndarray,                    # (S, T) int8
        cal: dict[str, np.ndarray],        # uzunluk T_ext
        bank: ProfileBank,
        statics: SegmentStatics,
        graph: SegmentGraph,
        bin_minutes: int,
        weather: dict[str, np.ndarray] | None = None,
    ) -> None:
        self.R = ratio
        self.cc = cc
        self.cal = cal
        self.bank = bank
        self.st = statics
        self.graph = graph
        self.bin_minutes = bin_minutes
        self.per_day = 1440 // bin_minutes
        self.per_hour = 60 // bin_minutes
        self.weather = weather
        self.S, self.T = ratio.shape
        self.city, self.district_a = self._aggregate_anomaly()
        self._nb_cache: dict[tuple[str, int], np.ndarray] = {}

    # ── anomali (A = R − haftalık profil) ─────────────────────────────────────
    # S×T'lik A tutulmaz (120 günde 656 MB; trainer 3 GB'a sığmıyordu): gereken kolonlarda / noktalarda
    # aynı float32 işlemle hesaplanır.
    def _prof_cols(self, cols: np.ndarray) -> np.ndarray:
        out = np.full((self.S, len(cols)), np.nan, np.float32)
        blocks = self.bank.block_of[cols]
        for b in np.unique(blocks):
            if b < 0:
                continue
            m = np.where(blocks == b)[0]
            c = cols[m]
            out[:, m] = self.bank.dow[b][:, self.cal["dow"][c], self.cal["slot"][c]]
        return out

    def _anomaly_cols(self, cols: np.ndarray) -> np.ndarray:
        return self.R[:, cols] - self._prof_cols(cols)

    def _anomaly_at(self, si: np.ndarray, ti: np.ndarray) -> np.ndarray:
        ok = (ti >= 0) & (ti < self.T)
        out = np.full(len(si), np.nan, dtype=np.float32)
        s, t = si[ok], ti[ok]
        b = self.bank.block_of[t].astype(np.int64)
        okb = b >= 0
        prof = np.full(len(s), np.nan, dtype=np.float32)
        prof[okb] = self.bank.dow[b[okb], s[okb], self.cal["dow"][t[okb]], self.cal["slot"][t[okb]]]
        out[ok] = self.R[s, t] - prof
        return out

    def _anomaly_lags(self, si: np.ndarray, oi: np.ndarray, lags) -> np.ndarray:
        return np.column_stack([self._anomaly_at(si, oi - j) for j in lags])

    def _aggregate_anomaly(self, chunk: int = 512) -> tuple[np.ndarray, np.ndarray]:
        """Şehir (tüm segmentlerin) ve ilçe ortalama anomalisi, kolon parçalarıyla."""
        D = int(self.st.district_id.max()) + 1 if self.S else 1
        city = np.zeros(self.T, np.float32)
        district = np.full((D, self.T), np.nan, np.float32)
        if not self.S:
            return city, district
        ind = sp.csr_matrix(
            (np.ones(self.S, np.float32), (self.st.district_id.astype(np.int64), np.arange(self.S))),
            shape=(D, self.S),
        )
        for c0 in range(0, self.T, chunk):
            cols = np.arange(c0, min(self.T, c0 + chunk))
            A = self._anomaly_cols(cols)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                city[cols] = np.nanmean(A, axis=0).astype(np.float32)
            fin = np.isfinite(A)
            num = ind @ np.where(fin, A, 0).astype(np.float32)
            den = ind @ fin.astype(np.float32)
            with np.errstate(invalid="ignore", divide="ignore"):
                district[:, cols] = np.where(den > 0, num / np.maximum(den, 1), np.nan).astype(np.float32)
        district[0, :] = np.nan  # ilçesi bilinmeyenler için anlamsız
        return city, district

    # ── yardımcılar ───────────────────────────────────────────────────────────
    @staticmethod
    def _g(M: np.ndarray, si: np.ndarray, ti: np.ndarray) -> np.ndarray:
        T = M.shape[1]
        ok = (ti >= 0) & (ti < T)
        out = np.full(len(si), np.nan, dtype=np.float32)
        out[ok] = M[si[ok], ti[ok]]
        return out

    def _g1(self, v: np.ndarray, ti: np.ndarray) -> np.ndarray:
        ok = (ti >= 0) & (ti < len(v))
        out = np.full(len(ti), np.nan, dtype=np.float32)
        out[ok] = v[ti[ok]]
        return out

    def _lag_stack(self, M: np.ndarray, si: np.ndarray, oi: np.ndarray, lags) -> np.ndarray:
        return np.column_stack([self._g(M, si, oi - j) for j in lags])

    def _neighbors(self, names, cols_fn, si: np.ndarray, oi: np.ndarray, chunk: int = 256) -> list[np.ndarray]:
        """Komşu ağırlıklı ortalamaları; cols_fn(cols) → (S, len(cols)) matris parçası. Aynı kolon parçası
        tüm komşuluk matrislerinde kullanılır (anomali bir kez hesaplanır)."""
        Ws = [getattr(self.graph, n) for n in names]
        outs = [np.full(len(si), np.nan, dtype=np.float32) for _ in names]
        if all(W.nnz == 0 for W in Ws):
            return outs
        ok = (oi >= 0) & (oi < self.T)
        cols = np.unique(oi[ok])
        for c0 in range(0, len(cols), chunk):
            cc_ = cols[c0:c0 + chunk]
            sel = ok & (oi >= cc_[0]) & (oi <= cc_[-1])
            if not sel.any():
                continue
            X = cols_fn(cc_)
            fin = np.isfinite(X)
            Xz = np.where(fin, X, 0).astype(np.float32)
            finf = fin.astype(np.float32)
            pos = np.searchsorted(cc_, oi[sel])
            for W, out in zip(Ws, outs, strict=True):
                if W.nnz == 0:
                    continue
                num = W @ Xz
                den = W @ finf
                with np.errstate(invalid="ignore", divide="ignore"):
                    val = np.where(den > 0, num / np.maximum(den, 1e-9), np.nan).astype(np.float32)
                out[sel] = val[si[sel], pos]
        return outs

    # ── ana fonksiyon ─────────────────────────────────────────────────────────
    def build(self, si: np.ndarray, oi: np.ndarray, k: int, use_weather: bool = False) -> dict[str, np.ndarray]:
        si = np.asarray(si, dtype=np.int64)
        oi = np.asarray(oi, dtype=np.int64)
        ti = oi + k
        cal = self.cal
        P = self.per_day
        H = self.per_hour
        f: dict[str, np.ndarray] = {}

        slot_t = cal["slot"][ti].astype(np.float32)
        f["slot_t"] = slot_t
        f["tod_sin_t"] = np.sin(2 * np.pi * slot_t / P).astype(np.float32)
        f["tod_cos_t"] = np.cos(2 * np.pi * slot_t / P).astype(np.float32)
        f["dow_t"] = cal["dow"][ti].astype(np.float32)
        f["dowraw_t"] = cal["dow_raw"][ti].astype(np.float32)
        f["daytype_t"] = cal["daytype"][ti].astype(np.float32)
        f["hol_t"] = cal["holiday"][ti].astype(np.float32)
        f["half_t"] = cal["half_day"][ti].astype(np.float32)
        f["slot_o"] = cal["slot"][oi].astype(np.float32)

        block = self.bank.block_of[oi].astype(np.int64)
        f["prof_t"] = self.bank.lookup("dow", block, si, cal["dow"][ti], cal["slot"][ti])
        f["prof_dt_t"] = self.bank.lookup("daytype", block, si, cal["daytype"][ti], cal["slot"][ti])
        f["prof_o"] = self.bank.lookup("dow", block, si, cal["dow"][oi], cal["slot"][oi])
        f["prof_delta"] = f["prof_t"] - f["prof_o"]
        amp = np.full(len(si), np.nan, np.float32)
        okb = block >= 0
        amp[okb] = self.bank.amp[block[okb], si[okb]]
        f["prof_amp"] = amp

        R = self.R
        last4 = self._lag_stack(R, si, oi, range(H))
        f["r0"] = last4[:, 0]
        f["r1"] = self._g(R, si, oi - 1)
        f["r2"] = self._g(R, si, oi - 2)
        f["r3"] = self._g(R, si, oi - 3)
        f["r_mean_1h"] = _nanmean_rows(last4)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            f["r_min_1h"] = np.nanmin(last4, axis=1).astype(np.float32)
            f["r_max_1h"] = np.nanmax(last4, axis=1).astype(np.float32)
        f["r_mean_3h"] = _nanmean_rows(self._lag_stack(R, si, oi, range(3 * H)))
        f["nvalid_1h"] = np.isfinite(last4).sum(axis=1).astype(np.float32)
        cc0 = self._g(self.cc, si, oi)
        f["cc0"] = np.where(cc0 > 0, cc0, np.nan).astype(np.float32)
        f["r_trend_1h"] = f["r0"] - self._g(R, si, oi - H)

        a_last = self._anomaly_lags(si, oi, range(H))
        f["a0"] = a_last[:, 0]
        f["a1"] = self._anomaly_at(si, oi - 1)
        f["a_mean_1h"] = _nanmean_rows(a_last)
        f["a_mean_3h"] = _nanmean_rows(self._anomaly_lags(si, oi, range(3 * H)))
        f["a_mean_24h"] = _nanmean_rows(self._anomaly_lags(si, oi, range(0, P, H)))
        f["a_day_t"] = self._anomaly_at(si, ti - P)
        f["a_week_t"] = self._anomaly_at(si, ti - 7 * P)
        f["r_day_t"] = self._g(R, si, ti - P)
        f["r_week_t"] = self._g(R, si, ti - 7 * P)

        f["down_a0"], f["up_a0"], f["down2_a0"], f["near_a0"] = self._neighbors(
            ("down", "up", "down2", "near"), self._anomaly_cols, si, oi)
        (f["down_r0"],) = self._neighbors(("down",), lambda c: R[:, c], si, oi)
        dist = self.st.district_id[si].astype(np.int64)
        okt = (oi >= 0) & (oi < self.T)
        da = np.full(len(si), np.nan, np.float32)
        da[okt] = self.district_a[dist[okt], oi[okt]]
        f["dist_a0"] = da
        f["city_a0"] = self._g1(self.city, oi)
        f["city_trend_1h"] = f["city_a0"] - self._g1(self.city, oi - H)

        f["ff"] = self.st.ff[si].astype(np.float32)
        f["mean_ratio"] = self.st.mean_ratio[si].astype(np.float32)
        f["std_ratio"] = self.st.std_ratio[si].astype(np.float32)
        f["length_m"] = self.st.length_m[si].astype(np.float32)
        f["district_id"] = self.st.district_id[si].astype(np.float32)
        f["n_down"] = self.graph.n_down[si].astype(np.float32)
        f["n_up"] = self.graph.n_up[si].astype(np.float32)

        if use_weather:
            w = self.weather or {}
            rain = w.get("rain")
            snow = w.get("snow")
            f["rain_t"] = self._g1(rain, ti) if rain is not None else np.full(len(si), np.nan, np.float32)
            f["rain_o"] = self._g1(rain, oi) if rain is not None else np.full(len(si), np.nan, np.float32)
            f["snow_t"] = self._g1(snow, ti) if snow is not None else np.full(len(si), np.nan, np.float32)
        return f

    def matrix(self, si, oi, k: int, names: list[str]) -> np.ndarray:
        f = self.build(si, oi, k, use_weather=any(n in WEATHER_FEATURES for n in names))
        # sütunlar sözlükten çekilerek: column_stack sözlük + matris kopyasını aynı anda tutardı (1M satırda ~200 MB)
        X = np.empty((len(si), len(names)), dtype=np.float32)
        for j, n in enumerate(names):
            X[:, j] = f.pop(n)
        return X

    def target_residual(self, si: np.ndarray, oi: np.ndarray, k: int, prof_t: np.ndarray) -> np.ndarray:
        return self._g(self.R, np.asarray(si), np.asarray(oi) + k) - prof_t


def segment_ratio_stats(ratio: np.ndarray, cols, chunk_rows: int = 1024) -> tuple[np.ndarray, np.ndarray]:
    """cols: kolon dilimi ya da indeksleri. Satır parçalarıyla: nanmean/nanstd tüm matrisin kopyalarını açardı."""
    # indeks dizisiyle kopya: nanmean'in toplama sırası kopyanın bellek düzenine bağlı, sonuç eskisiyle aynı kalsın
    idx = np.arange(ratio.shape[1])[cols]
    means, stds = [], []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for r0 in range(0, ratio.shape[0], chunk_rows):
            sub = ratio[r0:r0 + chunk_rows, idx]
            means.append(np.nanmean(sub, axis=1))
            stds.append(np.nanstd(sub, axis=1))
    mean = np.concatenate(means) if means else np.empty(0, np.float32)
    std = np.concatenate(stds) if stds else np.empty(0, np.float32)
    mean = np.where(np.isfinite(mean), mean, np.nanmean(mean) if np.isfinite(mean).any() else 0.85)
    std = np.where(np.isfinite(std), std, np.nanmean(std) if np.isfinite(std).any() else 0.1)
    return mean.astype(np.float32), std.astype(np.float32)
