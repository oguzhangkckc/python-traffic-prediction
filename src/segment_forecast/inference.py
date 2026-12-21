"""
Canlı tahmin: artefaktı yükle, son ~7 günlük 15 dk'lık paneli ver, tüm segmentler × tüm ufuklar
için tahmin üret.

Panel gereksinimi: origin bin'i panelin son kolonu olmalı (son TAMAMLANMIŞ bin). Haftalık lag
özellikleri için panel en az 7 gün + 1 saat geriye gitmeli; daha kısa panelde bu özellikler
NaN olur (model yine çalışır, doğruluk biraz düşer).

Ufuk başına sunulan tahminci artefaktın meta.serving'inden gelir (model / persistence / profile);
baseline sunulan ufkun LightGBM modeli hiç yüklenmez.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from src.segment_forecast.calendar import calendar_arrays
from src.segment_forecast.features import FeatureContext
from src.segment_forecast.model import (
    Artifact,
    model_ratio,
    partial_days,
    persistence_ratio,
    profile_ratio,
    update_manifest_entry,
)
from src.segment_forecast.profile import ProfileBank, classes_of, ratio_to_class, to_ratio
from src.segment_forecast.store import Panel

logger = logging.getLogger(__name__)


@dataclass
class ForecastResult:
    version: str
    origin_bin_start: pd.Timestamp          # son tamamlanmış bin'in başlangıcı
    issued_at: pd.Timestamp                 # origin bin'inin bitişi (= veri kesim anı)
    bin_minutes: int
    seg_ids: np.ndarray                     # (S,)
    horizons_min: list[int]
    speed_kmh: dict[int, np.ndarray]        # h → (S,) float32
    ratio: dict[int, np.ndarray]
    congestion_class: dict[int, np.ndarray] # h → (S,) int8 (1..len(classes))
    has_recent_data: np.ndarray             # (S,) son 1 saatte veri var mı
    served: dict[int, str]                  # h → model | persistence | profile
    classes: tuple[int, ...] = (1, 2, 3, 4) # eşiklerin üretebildiği sınıflar

    def target_bin_start(self, h: int) -> pd.Timestamp:
        # h dk ufuk = origin'den k bin sonrası; k=1 → origin bitişinde başlayan bin
        return self.origin_bin_start + pd.Timedelta(minutes=h)

    def to_frame(self) -> pd.DataFrame:
        frames = []
        for h in self.horizons_min:
            frames.append(pd.DataFrame({
                "segment_id": self.seg_ids,
                "horizon_min": h,
                "target_bin_start": self.target_bin_start(h),
                "speed_kmh": self.speed_kmh[h],
                "ratio": self.ratio[h],
                "congestion_class": self.congestion_class[h],
            }))
        return pd.concat(frames, ignore_index=True)


class SegmentForecaster:
    def __init__(self, artifact: Artifact) -> None:
        self.art = artifact
        self.meta = artifact.meta
        self.bin_minutes = int(self.meta["bin_minutes"])
        self.horizons = [int(h) for h in self.meta["horizons_min"]]
        self.features = list(self.meta["features"])
        self.use_weather = bool(self.meta.get("use_weather"))
        self.serving = {int(h): (v or {}).get("kind") or "model" for h, v in (self.meta.get("serving") or {}).items()}
        self.classes = tuple(int(c) for c in self.meta.get("classes") or classes_of(artifact.statics.thresholds))

    def served(self, h: int) -> str:
        return self.serving.get(int(h), "model")

    @classmethod
    def load(cls, root: str | Path, version: str | None = None) -> "SegmentForecaster":
        return cls(Artifact.load(Path(root), version))

    @property
    def version(self) -> str:
        return self.art.version

    @property
    def seg_ids(self) -> np.ndarray:
        return self.art.seg_ids

    def refresh_profile(self, store, end: pd.Timestamp, window_days: int, chunk_rows: int = 1500,
                        min_day_hours: int | None = None) -> dict:
        """Modeli yeniden eğitmeden haftalık profili son `window_days` günlük veriyle yenile.

        Segmentler parça parça okunur (bellek ~ chunk_rows × gün × 96 × 4 bayt, medyan kopyalarıyla birkaç
        katı). Depoda min_day_hours'tan az saati olan günler (varsayılan eğitimdeki değer) profile girmez.
        Döner: kullanılan gün sayısı, dışarıda kalan gün sayısı ve kapsama.
        """
        from src.segment_forecast.profile import _finalize, _raw_profile
        from src.segment_forecast.store import load_panel

        bm = self.bin_minutes
        per_day = 1440 // bm
        end = pd.Timestamp(end)
        start = end - pd.Timedelta(days=window_days)
        min_hours = min_day_hours if min_day_hours is not None else int(
            (self.meta.get("config") or {}).get("min_day_hours", 20))
        excluded = partial_days(store, start.date(), (end - pd.Timedelta(microseconds=1)).date(), min_hours)
        seg = self.art.seg_ids
        S = len(seg)
        P = per_day
        prof_dow = np.empty((S, 7, P), np.float32)
        prof_dt = np.empty((S, 3, P), np.float32)
        seg_slot = np.empty((S, P), np.float32)
        cal = None
        cov = []
        for r0 in range(0, S, chunk_rows):
            r1 = min(S, r0 + chunk_rows)
            panel = load_panel(store, start, end, bm, seg_ids=seg[r0:r1])
            for d in excluded:
                lo = panel.index_of(pd.Timestamp(d, tz="UTC"))
                panel.speed[:, max(lo, 0):lo + P] = np.nan
            if cal is None:
                cal = calendar_arrays(panel.times(), bm)
            R = to_ratio(panel.speed, self.art.statics.ff[r0:r1])
            cov.append(np.isfinite(R).mean())
            a, b, c = _raw_profile(R, cal["local_day"], cal["slot"], cal["dow"], np.arange(panel.T), P, 6.0)
            prof_dow[r0:r1], prof_dt[r0:r1], seg_slot[r0:r1] = a, b, c
        coverage = float(np.mean(cov)) if cov else 0.0
        if coverage < 0.05:
            raise ValueError(f"Profil yenileme için yetersiz veri (kapsama %{100 * coverage:.1f})")
        self.art.profile = _finalize(prof_dow, prof_dt, seg_slot)
        return {"window_days": window_days, "excluded_days": len(excluded), "coverage": round(coverage, 4),
                "end": str(end)}

    def save_profile(self, root: str | Path) -> Path:
        d = Path(root) / self.version
        tmp = d / "profile.tmp.npz"
        np.savez_compressed(
            tmp,
            dow=self.art.profile.dow.astype(np.float16),
            daytype=self.art.profile.daytype.astype(np.float16),
            amp=self.art.profile.amp.astype(np.float32),
            seg_ids=self.art.seg_ids,
        )
        target = d / "profile.npz"
        if target.exists():
            target.replace(d / "profile.prev.npz")
        tmp.replace(target)
        update_manifest_entry(d, "profile.npz")
        return target

    def history_bins_needed(self) -> int:
        per_day = 1440 // self.bin_minutes
        return 7 * per_day + 60 // self.bin_minutes

    def predict(self, panel: Panel, weather: dict[str, np.ndarray] | None = None) -> ForecastResult:
        if panel.bin_minutes != self.bin_minutes:
            raise ValueError("Panel bin süresi artefaktla uyuşmuyor")
        if not np.array_equal(panel.seg_ids, self.art.seg_ids):
            raise ValueError("Panel segment listesi artefaktla aynı olmalı (panel_from_frame(seg_ids=...))")
        bm = self.bin_minutes
        max_k = max(self.horizons) // bm
        T = panel.T
        T_ext = T + max_k
        cal = calendar_arrays(panel.times(extra=max_k), bm)
        R = to_ratio(panel.speed, self.art.statics.ff)
        bank = ProfileBank.single(self.art.profile, T_ext)
        ctx = FeatureContext(R, panel.cc, cal, bank, self.art.statics, self.art.graph, bm, weather)
        S = panel.S
        si = np.arange(S)
        o = T - 1
        oi = np.full(S, o)
        speeds, ratios, classes, served = {}, {}, {}, {}
        for h in self.horizons:
            k = h // bm
            f = ctx.build(si, oi, k, use_weather=self.use_weather)
            served[h] = kind = self.served(h)
            if kind == "model":
                X = np.column_stack([f[n] for n in self.features]).astype(np.float32)
                r = model_ratio(f, self.art.boosters[h].predict(X))
            elif kind == "persistence":
                r = persistence_ratio(f)
            else:
                r = profile_ratio(f)
            r = r.astype(np.float32)
            ratios[h] = r
            speeds[h] = (r * self.art.statics.ff).astype(np.float32)
            classes[h] = ratio_to_class(r, self.art.statics.thresholds)
        recent = np.isfinite(panel.speed[:, max(0, T - 60 // bm):T]).any(axis=1)
        origin_start = panel.t0 + o * panel.bin_delta
        return ForecastResult(
            version=self.version,
            origin_bin_start=origin_start,
            issued_at=origin_start + panel.bin_delta,
            bin_minutes=bm,
            seg_ids=panel.seg_ids,
            horizons_min=self.horizons,
            speed_kmh=speeds,
            ratio=ratios,
            congestion_class=classes,
            has_recent_data=recent,
            served=served,
            classes=self.classes,
        )
