"""
Segment istatistikleri ve haftalık profiller.

- Serbest akış hızı (ff): segment hızlarının yüksek yüzdeliği (varsayılan p90). Hız / ff = "oran"
  tüm segmentleri aynı ölçeğe getirir; böylece 12K segment için TEK global model eğitilebilir.
- Profil: (segment, gün, günün 15 dk'lık dilimi) için tipik oran (medyan, ±1 dilim yumuşatma).
  İki seviye: gün tipi (hafta içi / cumartesi / pazar+tatil) ve haftanın günü (az veride gün
  tipine doğru büzülür).
- Sınıf eşikleri: segment başına oran → TKM yoğunluk sınıfı (1..4) eşikleri, tek boyutlu
  karar kütüğü (stump) ile öğrenilir. Tahmin edilen hız bu eşiklerle sınıfa çevrilir.

Eğitimde profil SIZINTISIZ hesaplanır: zaman blokları halinde, her blok için yalnızca blok
başlangıcından ÖNCEKİ `window_days` günlük veri kullanılır (ProfileBank). Canlıda tek bir blok
(son pencere) kullanılır.
"""

from __future__ import annotations

import logging
import warnings
from dataclasses import dataclass, field

import numpy as np

from src.segment_forecast.calendar import (
    DAYTYPE_SATURDAY,
    DAYTYPE_SUNDAY,
    DAYTYPE_WEEKDAY,
    N_DAYTYPES,
)

logger = logging.getLogger(__name__)

RATIO_MAX = 1.6
DEFAULT_THRESHOLDS = np.array([0.70, 0.50, 0.30, 0.15], dtype=np.float32)
MAX_CLASSES = len(DEFAULT_THRESHOLDS) + 1
_DOW_TO_DAYTYPE = np.array([0, 0, 0, 0, 0, DAYTYPE_SATURDAY, DAYTYPE_SUNDAY], dtype=np.int8)


def _nanmedian(a: np.ndarray, axis: int) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmedian(a, axis=axis)


def _nanmean(a: np.ndarray, axis: int) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmean(a, axis=axis)


# ── Serbest akış hızı ve oran ─────────────────────────────────────────────────

def free_flow_speed(speed: np.ndarray, q: float = 90.0, min_obs: int = 50) -> np.ndarray:
    """(S, T) hız matrisinden segment başına serbest akış hızı."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        ff = np.nanpercentile(speed, q, axis=1).astype(np.float32)
    n = np.isfinite(speed).sum(axis=1)
    good = np.isfinite(ff) & (n >= min_obs)
    fallback = float(np.nanmedian(ff[good])) if good.any() else 50.0
    ff = np.where(good, ff, fallback).astype(np.float32)
    return np.maximum(ff, 10.0)


def to_ratio(speed: np.ndarray, ff: np.ndarray) -> np.ndarray:
    r = speed / ff[:, None]
    np.clip(r, 0.0, RATIO_MAX, out=r)
    return r.astype(np.float32, copy=False)


# ── Sınıf eşikleri ─────────────────────────────────────────────────────────────

def fit_class_thresholds(
    ratio: np.ndarray,
    cc: np.ndarray,
    max_samples: int = 4000,
    min_valid: int = 40,
    seed: int = 0,
    n_classes: int = 4,
    chunk_rows: int = 1000,
) -> np.ndarray:
    """Segment başına oran eşikleri (S, n_classes − 1): sınıf>k  ⇔  oran < θk  (k=1..n_classes−1).
    Segmentler chunk_rows'luk parçalarla (14K segment × 4000 örnekte tek parça ~3,5 GB geçici bellek)."""
    if not 2 <= n_classes <= MAX_CLASSES:
        raise ValueError(f"n_classes 2..{MAX_CLASSES} olmalı: {n_classes}")
    K = n_classes - 1
    S, T = ratio.shape
    rng = np.random.default_rng(seed)
    cols = np.sort(rng.choice(T, size=min(max_samples, T), replace=False)) if T else np.array([], int)
    thr = np.full((S, K), np.nan, dtype=np.float32)
    for r0 in range(0, S, chunk_rows):
        r1 = min(S, r0 + chunk_rows)
        thr[r0:r1] = _row_thresholds(ratio[r0:r1][:, cols], cc[r0:r1][:, cols], K, min_valid)

    glob = DEFAULT_THRESHOLDS[:K].copy()
    for k in range(K):
        col = thr[:, k]
        fin = np.isfinite(col)
        if fin.sum() >= 5:
            glob[k] = float(np.median(col[fin]))
    thr = np.where(np.isfinite(thr), thr, glob[None, :])
    for k in range(1, K):
        thr[:, k] = np.minimum(thr[:, k], thr[:, k - 1])
    return thr.astype(np.float32)


def _row_thresholds(r: np.ndarray, c: np.ndarray, K: int, min_valid: int) -> np.ndarray:
    S = r.shape[0]
    r = r.astype(np.float32)
    c = c.astype(np.int16)
    valid = np.isfinite(r) & (c > 0)
    r = np.where(valid, r, np.nan)
    order = np.argsort(r, axis=1, kind="stable")  # NaN'lar sona
    rs = np.take_along_axis(r, order, axis=1)
    cs = np.take_along_axis(np.where(valid, c, 0), order, axis=1)
    vs = np.take_along_axis(valid, order, axis=1)
    nvalid = vs.sum(axis=1)

    thr = np.full((S, K), np.nan, dtype=np.float32)
    for k in range(1, K + 1):
        y = (cs > k) & vs
        n0 = (~(cs > k)) & vs
        cy = np.concatenate([np.zeros((S, 1), np.int32), np.cumsum(y, axis=1)], axis=1)
        cn = np.concatenate([np.zeros((S, 1), np.int32), np.cumsum(n0, axis=1)], axis=1)
        total_n0 = cn[:, -1:]
        correct = cy + (total_n0 - cn)  # i konumundan öncekiler "sınıf>k" tahmin
        pos = np.arange(correct.shape[1])[None, :]
        correct = np.where(pos <= nvalid[:, None], correct, -1)
        best = np.argmax(correct, axis=1)
        has_pos = cy[:, -1] > 0
        has_neg = total_n0[:, 0] > 0
        ok = (nvalid >= min_valid) & has_pos & has_neg & (best > 0) & (best < nvalid)
        rows = np.where(ok)[0]
        lo = rs[rows, best[rows] - 1]
        hi = rs[rows, best[rows]]
        thr[rows, k - 1] = 0.5 * (lo + hi)
    return thr


def ratio_to_class(ratio: np.ndarray, thr: np.ndarray) -> np.ndarray:
    """ratio (n,) ve thr (n, K) → sınıf (n,) int8 (1..K+1). NaN → 0."""
    cls = 1 + (ratio[:, None] < thr).sum(axis=1)
    return np.where(np.isfinite(ratio), cls, 0).astype(np.int8)


def classes_of(thresholds: np.ndarray) -> tuple[int, ...]:
    """Eşiklerin üretebildiği sınıflar: K eşik → 1..K+1."""
    return tuple(range(1, thresholds.shape[1] + 2))


# ── Profiller ─────────────────────────────────────────────────────────────────

@dataclass
class Profile:
    dow: np.ndarray          # (S, 7, P) float32
    daytype: np.ndarray      # (S, 3, P) float32
    amp: np.ndarray          # (S,) hafta içi profil genliği

    def to_float16(self) -> "Profile":
        return Profile(self.dow.astype(np.float16), self.daytype.astype(np.float16), self.amp.astype(np.float32))


def compute_profile(
    ratio: np.ndarray,
    local_day: np.ndarray,
    slot: np.ndarray,
    dow: np.ndarray,
    cols: np.ndarray,
    slots_per_day: int,
    shrink_k: float = 6.0,
    chunk_rows: int = 1000,
) -> Profile:
    """Verilen kolonlardaki (zaman indeksleri) veriden profil hesapla.

    Bellek için segmentler `chunk_rows`'luk parçalar halinde işlenir (12K segment × 56 gün
    tek seferde ~1 GB geçici bellek isterdi); global yedek profil tüm segmentlerden hesaplanır.
    """
    S = ratio.shape[0]
    P = slots_per_day
    if len(cols) == 0 or S == 0:
        flat = np.full((S, 7, P), np.nan, np.float32)
        return _finalize(flat, np.full((S, N_DAYTYPES, P), np.nan, np.float32), None)
    prof_dow = np.empty((S, 7, P), np.float32)
    prof_dt = np.empty((S, N_DAYTYPES, P), np.float32)
    seg_slot = np.empty((S, P), np.float32)
    for r0 in range(0, S, chunk_rows):
        r1 = min(S, r0 + chunk_rows)
        a, b, c = _raw_profile(ratio[r0:r1], local_day, slot, dow, cols, P, shrink_k)
        prof_dow[r0:r1], prof_dt[r0:r1], seg_slot[r0:r1] = a, b, c
    return _finalize(prof_dow, prof_dt, seg_slot)


def _raw_profile(ratio, local_day, slot, dow, cols, slots_per_day, shrink_k):
    S = ratio.shape[0]
    P = slots_per_day

    days = local_day[cols]
    d0 = days.min()
    nd = int(days.max() - d0 + 1)
    D = np.full((S, nd, P), np.nan, dtype=np.float32)
    D[:, days - d0, slot[cols]] = ratio[:, cols]
    # her günün haftanın-günü (tatil → 6) değeri
    day_dow = np.full(nd, -1, dtype=np.int8)
    day_dow[days - d0] = dow[cols]

    def smoothed_stack(sub: np.ndarray) -> np.ndarray:
        return np.concatenate([np.roll(sub, -1, axis=2), sub, np.roll(sub, 1, axis=2)], axis=1)

    prof_dt = np.full((S, N_DAYTYPES, P), np.nan, dtype=np.float32)
    for dt in (DAYTYPE_WEEKDAY, DAYTYPE_SATURDAY, DAYTYPE_SUNDAY):
        sel = np.where((day_dow >= 0) & (_DOW_TO_DAYTYPE[np.clip(day_dow, 0, 6)] == dt))[0]
        if len(sel):
            prof_dt[:, dt, :] = _nanmedian(smoothed_stack(D[:, sel, :]), axis=1)

    prof_dow = np.full((S, 7, P), np.nan, dtype=np.float32)
    for d in range(7):
        sel = np.where(day_dow == d)[0]
        base = prof_dt[:, _DOW_TO_DAYTYPE[d], :]
        if len(sel):
            st = smoothed_stack(D[:, sel, :])
            med = _nanmedian(st, axis=1)
            cnt = np.isfinite(st).sum(axis=1)
            w = cnt / (cnt + shrink_k)
            blended = np.where(np.isfinite(base), w * med + (1 - w) * base, med)
            prof_dow[:, d, :] = np.where(np.isfinite(med), blended, base)
        else:
            prof_dow[:, d, :] = base

    seg_slot = _nanmedian(D, axis=1)  # (S, P) gün tipinden bağımsız
    return prof_dow, prof_dt, seg_slot


def _finalize(prof_dow: np.ndarray, prof_dt: np.ndarray, seg_slot: np.ndarray | None) -> Profile:
    S, _, P = prof_dow.shape
    if seg_slot is None:
        seg_slot = np.full((S, P), np.nan, np.float32)
    glob_slot = _nanmedian(seg_slot, axis=0) if np.isfinite(seg_slot).any() else np.full(P, np.nan)
    glob_slot = np.where(np.isfinite(glob_slot), glob_slot, 0.85).astype(np.float32)
    seg_fill = np.where(np.isfinite(seg_slot), seg_slot, glob_slot[None, :])
    prof_dt = np.where(np.isfinite(prof_dt), prof_dt, seg_fill[:, None, :])
    prof_dow = np.where(np.isfinite(prof_dow), prof_dow, prof_dt[:, _DOW_TO_DAYTYPE, :])
    wk = prof_dt[:, DAYTYPE_WEEKDAY, :]
    amp = (wk.max(axis=1) - wk.min(axis=1)).astype(np.float32)
    return Profile(prof_dow.astype(np.float32), prof_dt.astype(np.float32), amp)


@dataclass
class ProfileBank:
    """Zaman bloklarına göre profiller. block_of[t] = t kolonunda geçerli profilin indeksi (-1: yok)."""

    dow: np.ndarray            # (B, S, 7, P) float16
    daytype: np.ndarray        # (B, S, 3, P) float16
    amp: np.ndarray            # (B, S) float32
    block_of: np.ndarray       # (T_ext,) int16
    block_starts: list[int] = field(default_factory=list)

    @classmethod
    def single(cls, profile: Profile, T_ext: int) -> "ProfileBank":
        p = profile.to_float16()
        return cls(p.dow[None], p.daytype[None], p.amp[None], np.zeros(T_ext, np.int16), [0])

    def lookup(self, which: str, block: np.ndarray, si: np.ndarray, d: np.ndarray, slot: np.ndarray) -> np.ndarray:
        arr = self.dow if which == "dow" else self.daytype
        ok = block >= 0
        out = np.full(len(si), np.nan, dtype=np.float32)
        out[ok] = arr[block[ok], si[ok], d[ok], slot[ok]].astype(np.float32)
        return out


def build_profile_bank(
    ratio: np.ndarray,
    cal: dict[str, np.ndarray],
    T: int,
    T_ext: int,
    slots_per_day: int,
    window_days: int,
    refresh_days: int,
    min_history_days: int,
) -> ProfileBank:
    """Blok başına sızıntısız profiller: blok b için [start_b - window, start_b) verisi."""
    per_day = slots_per_day
    first = min_history_days * per_day
    starts = list(range(first, T, refresh_days * per_day))
    if not starts:
        raise ValueError(
            f"Profil için yeterli geçmiş yok: en az {min_history_days} gün gerekli, panel {T / per_day:.1f} gün"
        )
    S = ratio.shape[0]
    B = len(starts)
    dow_arr = np.empty((B, S, 7, slots_per_day), np.float16)
    dt_arr = np.empty((B, S, N_DAYTYPES, slots_per_day), np.float16)
    amp_arr = np.empty((B, S), np.float32)
    block_of = np.full(T_ext, -1, np.int16)
    for b, st in enumerate(starts):
        lo = max(0, st - window_days * per_day)
        cols = np.arange(lo, st)
        prof = compute_profile(ratio, cal["local_day"], cal["slot"], cal["dow"], cols, slots_per_day)
        dow_arr[b] = prof.dow.astype(np.float16)
        dt_arr[b] = prof.daytype.astype(np.float16)
        amp_arr[b] = prof.amp
        end = starts[b + 1] if b + 1 < B else T_ext
        block_of[st:end] = b
        logger.info("Profil bloğu %d/%d: kolon %d-%d (pencere %d gün)", b + 1, B, st, end, (st - lo) // per_day)
    return ProfileBank(dow_arr, dt_arr, amp_arr, block_of, starts)
