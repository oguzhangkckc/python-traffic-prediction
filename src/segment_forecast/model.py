"""
Eğitim + backtest + artefakt.

Strateji: ufuk başına bir GLOBAL LightGBM (direct multi-horizon). Tüm segmentler tek modelde;
segmentler arası fark oran ölçeği, profil ve statik özelliklerle taşınır. Recursive tahmin
yerine her ufuk kendi modeline sahip → hata birikmesi yok.

Zaman bölmesi (sızıntısız):
    [ ilk min_history gün: yalnızca geçmiş ] [ eğitim origin'leri ] [ doğrulama (val_days) ] [ test (test_days) ]
    - Eğitim hedefleri doğrulama başlangıcından önce biter.
    - Erken durdurma doğrulama döneminde, raporlanan metrikler test döneminde (hiç görülmemiş).
    - Profil blok blok, yalnızca geçmiş veriden hesaplanır.
    - refit=True ise test sonrası tüm veriyle, bulunan iterasyon sayısıyla yeniden eğitilir
      (production modeli en güncel haftaları da görür).

Artefakt düzeni:
    <models_dir>/segment_forecast/<version>/
        meta.json  segments.parquet  profile.npz  graph.npz  model_h{dk}.txt  report.md
    <models_dir>/segment_forecast/LATEST     (aktif sürüm adı)
"""

from __future__ import annotations

import gc
import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from src.segment_forecast.calendar import calendar_arrays
from src.segment_forecast.evaluate import evaluate_horizon, format_report
from src.segment_forecast.features import (
    CATEGORICAL_FEATURES,
    FeatureContext,
    SegmentStatics,
    feature_names,
    segment_ratio_stats,
)
from src.segment_forecast.graph import SegmentGraph, build_graph, load_geometry, segment_static
from src.segment_forecast.profile import (
    RATIO_MAX,
    Profile,
    build_profile_bank,
    compute_profile,
    fit_class_thresholds,
    free_flow_speed,
    ratio_to_class,
    to_ratio,
)
from src.segment_forecast.store import BinStore, Panel, load_panel
from src.segment_forecast.weather import weather_arrays

logger = logging.getLogger(__name__)

DEFAULT_HORIZONS = [15, 30, 60, 120, 180, 360, 720, 1440]


@dataclass
class TrainConfig:
    bin_minutes: int = 15
    horizons_min: list[int] = field(default_factory=lambda: list(DEFAULT_HORIZONS))
    test_days: int = 7
    val_days: int = 7
    profile_window_days: int = 56
    profile_refresh_days: int = 7
    min_history_days: int = 7
    min_coverage: float = 0.05
    ff_quantile: float = 90.0
    max_train_rows: int = 1_500_000
    max_val_rows: int = 300_000
    max_test_rows: int = 1_000_000
    learning_rate: float = 0.05
    num_leaves: int = 127
    min_data_in_leaf: int = 200
    feature_fraction: float = 0.8
    bagging_fraction: float = 0.8
    lambda_l2: float = 1.0
    max_rounds: int = 3000
    early_stopping: int = 100
    objective: str = "l2"
    num_threads: int = 0
    refit: bool = True
    use_weather: bool = False
    seed: int = 42


# ── Artefakt ──────────────────────────────────────────────────────────────────

@dataclass
class Artifact:
    version: str
    seg_ids: np.ndarray
    statics: SegmentStatics
    profile: Profile
    graph: SegmentGraph
    district_names: list[str]
    meta: dict
    boosters: dict[int, object]

    def save(self, root: Path, make_latest: bool = True) -> Path:
        d = Path(root) / self.version
        d.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({
            "segment_id": self.seg_ids.astype(np.int64),
            "ff": self.statics.ff,
            "mean_ratio": self.statics.mean_ratio,
            "std_ratio": self.statics.std_ratio,
            "length_m": self.statics.length_m,
            "district_id": self.statics.district_id,
            "thr1": self.statics.thresholds[:, 0],
            "thr2": self.statics.thresholds[:, 1],
            "thr3": self.statics.thresholds[:, 2],
            "n_down": self.graph.n_down,
            "n_up": self.graph.n_up,
        }).to_parquet(d / "segments.parquet", index=False)
        np.savez_compressed(
            d / "profile.npz",
            dow=self.profile.dow.astype(np.float16),
            daytype=self.profile.daytype.astype(np.float16),
            amp=self.profile.amp.astype(np.float32),
            seg_ids=self.seg_ids,
        )
        self.graph.save(d / "graph.npz")
        for h, b in self.boosters.items():
            b.save_model(str(d / f"model_h{h}.txt"))
        meta = dict(self.meta)
        meta["district_names"] = self.district_names
        (d / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        if make_latest:
            tmp = Path(root) / "LATEST.tmp"
            tmp.write_text(self.version)
            tmp.replace(Path(root) / "LATEST")
        return d

    @classmethod
    def load(cls, root: Path, version: str | None = None) -> "Artifact":
        import lightgbm as lgb

        root = Path(root)
        if version is None:
            version = (root / "LATEST").read_text().strip()
        d = root / version
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        seg = pd.read_parquet(d / "segments.parquet")
        seg_ids = seg["segment_id"].to_numpy(np.int64)
        statics = SegmentStatics(
            ff=seg["ff"].to_numpy(np.float32),
            mean_ratio=seg["mean_ratio"].to_numpy(np.float32),
            std_ratio=seg["std_ratio"].to_numpy(np.float32),
            length_m=seg["length_m"].to_numpy(np.float32),
            district_id=seg["district_id"].to_numpy(np.int16),
            thresholds=seg[["thr1", "thr2", "thr3"]].to_numpy(np.float32),
        )
        z = np.load(d / "profile.npz")
        profile = Profile(z["dow"].astype(np.float32), z["daytype"].astype(np.float32), z["amp"])
        graph = SegmentGraph.load(d / "graph.npz")
        boosters = {int(h): lgb.Booster(model_file=str(d / f"model_h{h}.txt")) for h in meta["horizons_min"]}
        return cls(version, seg_ids, statics, profile, graph, meta.get("district_names", []), meta, boosters)


# ── Yardımcılar ───────────────────────────────────────────────────────────────

def _lgb_params(cfg: TrainConfig) -> dict:
    return {
        "objective": {"l2": "regression", "l1": "regression_l1", "huber": "huber"}.get(cfg.objective, cfg.objective),
        "learning_rate": cfg.learning_rate,
        "num_leaves": cfg.num_leaves,
        "min_data_in_leaf": cfg.min_data_in_leaf,
        "feature_fraction": cfg.feature_fraction,
        "bagging_fraction": cfg.bagging_fraction,
        "bagging_freq": 1,
        "lambda_l2": cfg.lambda_l2,
        "max_bin": 255,
        "metric": "l1",
        "num_threads": cfg.num_threads,
        "seed": cfg.seed,
        "verbose": -1,
    }


def sample_pairs(ctx: FeatureContext, o_lo: int, o_hi: int, k: int, n_max: int, rng: np.random.Generator):
    """[o_lo, o_hi) origin aralığından hedefi geçerli (segment, origin) çiftleri."""
    block_of = ctx.bank.block_of
    valid_o = np.where(block_of[: ctx.T] >= 0)[0]
    if len(valid_o) == 0:
        return np.empty(0, np.int64), np.empty(0, np.int64)
    o_lo = max(o_lo, int(valid_o[0]))
    o_hi = min(o_hi, ctx.T - k)
    if o_hi <= o_lo:
        return np.empty(0, np.int64), np.empty(0, np.int64)
    S = ctx.S
    total = S * (o_hi - o_lo)
    if total <= n_max * 1.3:
        si, oi = np.meshgrid(np.arange(S), np.arange(o_lo, o_hi), indexing="ij")
        si, oi = si.ravel(), oi.ravel()
        ok = np.isfinite(ctx.R[si, oi + k])
        si, oi = si[ok], oi[ok]
        if len(si) > n_max:
            pick = rng.choice(len(si), n_max, replace=False)
            si, oi = si[pick], oi[pick]
        return si.astype(np.int64), oi.astype(np.int64)
    out_s, out_o, got = [], [], 0
    for _ in range(6):
        m = int((n_max - got) * 1.6) + 1000
        si = rng.integers(0, S, m)
        oi = rng.integers(o_lo, o_hi, m)
        ok = np.isfinite(ctx.R[si, oi + k])
        out_s.append(si[ok])
        out_o.append(oi[ok])
        got += int(ok.sum())
        if got >= n_max:
            break
    si = np.concatenate(out_s)[:n_max]
    oi = np.concatenate(out_o)[:n_max]
    return si.astype(np.int64), oi.astype(np.int64)


def _utc_or(ts, default: pd.Timestamp) -> pd.Timestamp:
    ts = pd.Timestamp(ts) if ts is not None else pd.Timestamp(default)
    return ts.tz_localize("UTC") if ts.tz is None else ts.tz_convert("UTC")


def _persistence_ratio(f: dict) -> np.ndarray:
    r = f["r0"].copy()
    for alt in ("r1", "r2", "r3", "prof_t"):
        r = np.where(np.isfinite(r), r, f[alt])
    return r


def _build_context(panel: Panel, cal, cfg: TrainConfig, T_ext: int, stat_cols: np.ndarray, geom, district_names,
                   graph: SegmentGraph, weather) -> tuple[FeatureContext, list[str]]:
    per_day = 1440 // cfg.bin_minutes
    ff = free_flow_speed(panel.speed[:, stat_cols], q=cfg.ff_quantile)
    R = to_ratio(panel.speed, ff)
    thr = fit_class_thresholds(R[:, stat_cols], panel.cc[:, stat_cols], seed=cfg.seed)
    mean_r, std_r = segment_ratio_stats(R, stat_cols)
    length_m, district_id, district_names = segment_static(panel.seg_ids, geom, district_names)
    statics = SegmentStatics(ff, mean_r, std_r, length_m, district_id, thr)
    bank = build_profile_bank(
        R, cal, panel.T, T_ext, per_day, cfg.profile_window_days, cfg.profile_refresh_days, cfg.min_history_days,
    )
    ctx = FeatureContext(R, panel.cc, cal, bank, statics, graph, cfg.bin_minutes, weather)
    return ctx, district_names


def _train_one(X, y, Xv, yv, names, cfg: TrainConfig, num_rounds: int | None = None):
    import lightgbm as lgb

    params = _lgb_params(cfg)
    ds = lgb.Dataset(X, y, feature_name=names, categorical_feature=CATEGORICAL_FEATURES, free_raw_data=True)
    if Xv is not None and num_rounds is None:
        dv = lgb.Dataset(Xv, yv, reference=ds, feature_name=names, categorical_feature=CATEGORICAL_FEATURES)
        booster = lgb.train(
            params, ds, num_boost_round=cfg.max_rounds, valid_sets=[dv], valid_names=["val"],
            callbacks=[lgb.early_stopping(cfg.early_stopping, verbose=False), lgb.log_evaluation(0)],
        )
    else:
        booster = lgb.train(params, ds, num_boost_round=num_rounds or cfg.max_rounds)
    return booster


# ── Ana eğitim fonksiyonu ─────────────────────────────────────────────────────

def train(
    store: BinStore,
    out_root: Path,
    cfg: TrainConfig,
    geometry_path: str | None = None,
    start: pd.Timestamp | None = None,
    end: pd.Timestamp | None = None,
    weather_df: pd.DataFrame | None = None,
    version: str | None = None,
) -> tuple[Artifact, dict]:
    t_all = time.time()
    rng = np.random.default_rng(cfg.seed)
    days = store.days()
    if not days:
        raise ValueError(f"Bin deposu boş: {store.root}")
    start = _utc_or(start, pd.Timestamp(days[0]))
    end = _utc_or(end, pd.Timestamp(days[-1]) + pd.Timedelta(days=1))
    bm = cfg.bin_minutes
    per_day = 1440 // bm
    ks = {h: h // bm for h in cfg.horizons_min}
    if any(h % bm for h in cfg.horizons_min):
        raise ValueError("Ufuklar bin süresinin katı olmalı")
    max_k = max(ks.values())

    logger.info("Panel yükleniyor: %s → %s", start, end)
    panel = load_panel(store, start, end, bm, min_coverage=cfg.min_coverage)
    T = panel.T
    T_ext = T + max_k
    logger.info("Panel: %d segment × %d bin (%.1f gün), kapsama %.1f%%", panel.S, T, T / per_day, 100 * panel.coverage())
    cal = calendar_arrays(panel.times(extra=max_k), bm)
    weather = weather_arrays(weather_df, panel.times(extra=max_k)) if cfg.use_weather else None

    test_start = T - cfg.test_days * per_day
    val_start = test_start - cfg.val_days * per_day
    min_train = (cfg.min_history_days + 7) * per_day
    if val_start < min_train:
        raise ValueError(
            f"Yetersiz veri: en az {cfg.min_history_days + 7 + cfg.val_days + cfg.test_days} gün gerekli, "
            f"elde {T / per_day:.1f} gün var. --test-days/--val-days düşürülebilir."
        )

    geom = load_geometry(geometry_path) if geometry_path else None
    graph = build_graph(panel.seg_ids, geom)
    names = feature_names(cfg.use_weather)

    # ── 1) Backtest: test dönemi hiç görülmeden ──
    ctx, district_names = _build_context(panel, cal, cfg, T_ext, np.arange(test_start), geom, None, graph, weather)
    best_iters: dict[int, int] = {}
    metrics: dict[str, dict] = {}
    importances: dict[str, list] = {}
    test_boosters: dict[int, object] = {}
    for h in cfg.horizons_min:
        k = ks[h]
        t0 = time.time()
        si, oi = sample_pairs(ctx, 0, val_start - k, k, cfg.max_train_rows, rng)
        sv, ov = sample_pairs(ctx, val_start, test_start - k, k, cfg.max_val_rows, rng)
        X = ctx.matrix(si, oi, k, names)
        y = ctx.target_residual(si, oi, k, X[:, names.index("prof_t")])
        Xv = ctx.matrix(sv, ov, k, names)
        yv = ctx.target_residual(sv, ov, k, Xv[:, names.index("prof_t")])
        np.clip(y, -RATIO_MAX, RATIO_MAX, out=y)
        np.clip(yv, -RATIO_MAX, RATIO_MAX, out=yv)
        booster = _train_one(X, y, Xv, yv, names, cfg)
        best_iters[h] = max(int(booster.best_iteration or booster.current_iteration()), 50)
        del X, y, Xv, yv
        gc.collect()

        # test değerlendirmesi
        st_, ot_ = sample_pairs(ctx, test_start, T - k, k, cfg.max_test_rows, rng)
        f = ctx.build(st_, ot_, k, use_weather=cfg.use_weather)
        Xt = np.column_stack([f[n] for n in names]).astype(np.float32)
        r_model = np.clip(f["prof_t"] + booster.predict(Xt, num_iteration=best_iters[h]), 0.02, RATIO_MAX)
        r_pers = np.clip(_persistence_ratio(f), 0.0, RATIO_MAX)
        r_prof = np.clip(f["prof_t"], 0.0, RATIO_MAX)
        ff = ctx.st.ff[st_]
        thr = ctx.st.thresholds[st_]
        true_kmh = panel.speed[st_, ot_ + k]
        true_cls = panel.cc[st_, ot_ + k]
        preds = {"model": r_model * ff, "persistence": r_pers * ff, "profile": r_prof * ff}
        pcls = {n: ratio_to_class(v / ff, thr) for n, v in preds.items()}
        oracle = ratio_to_class(ctx.R[st_, ot_ + k], thr)
        m = evaluate_horizon(preds, pcls, true_kmh, true_cls, f["slot_t"], st_, bm, oracle)
        m["train_rows"] = int(len(si))
        m["best_iteration"] = best_iters[h]
        metrics[str(h)] = m
        gain = booster.feature_importance("gain")
        top = np.argsort(gain)[::-1][:15]
        importances[str(h)] = [[names[i], round(float(gain[i] / gain.sum()), 4)] for i in top]
        test_boosters[h] = booster
        logger.info(
            "h=%4d dk | MAE model %.2f · persistence %.2f · profil %.2f km/h | sınıf %.1f%% | %d iter | %.0fs",
            h, m["model"]["mae_kmh"], m["persistence"]["mae_kmh"], m["profile"]["mae_kmh"],
            100 * (m["model"].get("class_acc") or 0), best_iters[h], time.time() - t0,
        )

    # ── 2) Refit: tüm veriyle production modeli ──
    if cfg.refit:
        del ctx, test_boosters
        gc.collect()
        ctx, district_names = _build_context(panel, cal, cfg, T_ext, np.arange(T), geom, None, graph, weather)
        boosters = {}
        for h in cfg.horizons_min:
            k = ks[h]
            si, oi = sample_pairs(ctx, 0, T - k, k, cfg.max_train_rows, rng)
            X = ctx.matrix(si, oi, k, names)
            y = np.clip(ctx.target_residual(si, oi, k, X[:, names.index("prof_t")]), -RATIO_MAX, RATIO_MAX)
            boosters[h] = _train_one(X, y, None, None, names, cfg, num_rounds=int(best_iters[h] * 1.1))
            del X, y
            gc.collect()
            logger.info("refit h=%d dk tamam (%d iter)", h, int(best_iters[h] * 1.1))
    else:
        boosters = {}
        for h, b in test_boosters.items():
            boosters[h] = b

    # Canlı profil: son pencere
    last_cols = np.arange(max(0, T - cfg.profile_window_days * per_day), T)
    live_profile = compute_profile(ctx.R, cal["local_day"], cal["slot"], cal["dow"], last_cols, per_day)

    version = version or datetime.now(timezone.utc).strftime("v%Y%m%d_%H%M")
    meta = {
        "version": version,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "bin_minutes": bm,
        "horizons_min": cfg.horizons_min,
        "features": names,
        "use_weather": cfg.use_weather,
        "data_start": str(panel.t0),
        "data_end": str(panel.t0 + T * panel.bin_delta),
        "test_start": str(panel.t0 + test_start * panel.bin_delta),
        "val_start": str(panel.t0 + val_start * panel.bin_delta),
        "n_segments": int(panel.S),
        "coverage": round(panel.coverage(), 4),
        "best_iterations": {str(h): v for h, v in best_iters.items()},
        "metrics": metrics,
        "feature_importance": importances,
        "config": asdict(cfg),
        "refit": cfg.refit,
        "train_seconds": round(time.time() - t_all, 1),
    }
    art = Artifact(version, panel.seg_ids, ctx.st, live_profile, graph, district_names, meta, boosters)
    d = art.save(Path(out_root))
    report = format_report(metrics, meta)
    (d / "report.md").write_text(report, encoding="utf-8")
    logger.info("Artefakt kaydedildi: %s (%.0f s)", d, time.time() - t_all)
    return art, metrics
