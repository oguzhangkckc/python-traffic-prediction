"""
Doğruluk metrikleri ve baseline'lar.

Her ufuk için test döneminde (eğitimde hiç görülmemiş son N gün) şu tahminler karşılaştırılır:
    model        : LightGBM
    persistence  : "şu an nasılsa öyle kalır" (son geçerli değer; yoksa profil)
    profile      : tarihsel haftalık profil ("bu saatte genelde böyle")

Metrikler (hız km/h ve TKM sınıfı 1-4 üzerinden):
    mae_kmh, rmse_kmh, mape (≥ 5 km/h hedeflerde), class_acc (birebir sınıf),
    class_within1 (±1 sınıf), jam_precision/recall/f1 (sınıf ≥ 3 = "yoğun/çok yoğun"),
    skill_vs_best_baseline = 1 − MAE_model / min(MAE_persistence, MAE_profile)
"""

from __future__ import annotations

import numpy as np

PEAK_SLOTS_LOCAL = [(7 * 60, 10 * 60), (17 * 60, 20 * 60)]


def _safe(x) -> float | None:
    x = float(x)
    return None if not np.isfinite(x) else round(x, 4)


def regression_metrics(pred_kmh: np.ndarray, true_kmh: np.ndarray) -> dict:
    ok = np.isfinite(pred_kmh) & np.isfinite(true_kmh)
    p, t = pred_kmh[ok], true_kmh[ok]
    if len(t) == 0:
        return {"n": 0}
    err = p - t
    big = t >= 5
    return {
        "n": int(len(t)),
        "mae_kmh": _safe(np.mean(np.abs(err))),
        "rmse_kmh": _safe(np.sqrt(np.mean(err ** 2))),
        "bias_kmh": _safe(np.mean(err)),
        "mape": _safe(np.mean(np.abs(err[big]) / t[big])) if big.any() else None,
    }


def class_metrics(pred_cls: np.ndarray, true_cls: np.ndarray) -> dict:
    ok = (pred_cls > 0) & (true_cls > 0)
    p, t = pred_cls[ok].astype(int), true_cls[ok].astype(int)
    if len(t) == 0:
        return {"n_cls": 0}
    pj, tj = p >= 3, t >= 3
    tp = int((pj & tj).sum())
    prec = tp / max(int(pj.sum()), 1)
    rec = tp / max(int(tj.sum()), 1)
    f1 = 2 * prec * rec / max(prec + rec, 1e-9)
    return {
        "n_cls": int(len(t)),
        "class_acc": _safe(np.mean(p == t)),
        "class_within1": _safe(np.mean(np.abs(p - t) <= 1)),
        "jam_share_true": _safe(tj.mean()),
        "jam_precision": _safe(prec) if pj.any() else None,
        "jam_recall": _safe(rec) if tj.any() else None,
        "jam_f1": _safe(f1) if (pj.any() or tj.any()) else None,
    }


def peak_mask(slot_t: np.ndarray, bin_minutes: int) -> np.ndarray:
    minute = slot_t.astype(int) * bin_minutes
    m = np.zeros(len(slot_t), dtype=bool)
    for lo, hi in PEAK_SLOTS_LOCAL:
        m |= (minute >= lo) & (minute < hi)
    return m


def evaluate_horizon(
    pred: dict[str, np.ndarray],       # isim → tahmin hız (km/h)
    pred_cls: dict[str, np.ndarray],   # isim → tahmin sınıfı
    true_kmh: np.ndarray,
    true_cls: np.ndarray,
    slot_t: np.ndarray,
    seg_idx: np.ndarray,
    bin_minutes: int,
    oracle_cls: np.ndarray | None = None,
) -> dict:
    out: dict = {}
    peak = peak_mask(slot_t, bin_minutes)
    for name in pred:
        m = regression_metrics(pred[name], true_kmh)
        m.update(class_metrics(pred_cls[name], true_cls))
        mp = regression_metrics(pred[name][peak], true_kmh[peak])
        m["peak_mae_kmh"] = mp.get("mae_kmh")
        m["peak_n"] = mp.get("n", 0)
        out[name] = m
    if "model" in pred:
        # segment bazlı MAE dağılımı (model)
        err = np.abs(pred["model"] - true_kmh)
        ok = np.isfinite(err)
        if ok.any():
            sums = np.bincount(seg_idx[ok], weights=err[ok])
            cnts = np.bincount(seg_idx[ok])
            seg_mae = sums[cnts >= 20] / cnts[cnts >= 20]
            if len(seg_mae):
                out["model"]["segment_mae_p50"] = _safe(np.percentile(seg_mae, 50))
                out["model"]["segment_mae_p90"] = _safe(np.percentile(seg_mae, 90))
        base = [out[b]["mae_kmh"] for b in ("persistence", "profile") if b in out and out[b].get("mae_kmh")]
        if base and out["model"].get("mae_kmh"):
            out["model"]["skill_vs_best_baseline"] = _safe(1 - out["model"]["mae_kmh"] / min(base))
    if oracle_cls is not None:
        ok = (oracle_cls > 0) & (true_cls > 0)
        out["class_mapping_oracle_acc"] = _safe(np.mean(oracle_cls[ok] == true_cls[ok])) if ok.any() else None
    return out


def format_report(metrics: dict, meta: dict) -> str:
    """Markdown özet raporu (Türkçe)."""
    lines = [
        "# Segment Trafik Tahmini — Backtest Raporu",
        "",
        f"- Model sürümü: `{meta.get('version')}`",
        f"- Veri aralığı: {meta.get('data_start')} → {meta.get('data_end')} (UTC)",
        f"- Test dönemi: {meta.get('test_start')} → {meta.get('data_end')} (eğitimde görülmedi)",
        f"- Segment sayısı: {meta.get('n_segments')}",
        f"- Bin: {meta.get('bin_minutes')} dk · Ufuklar: {', '.join(_hlabel(h) for h in meta.get('horizons_min', []))}",
        "",
        "## Ufuk bazında doğruluk (test dönemi)",
        "",
        "| Ufuk | MAE model | MAE persistence | MAE profil | Skill | Sınıf doğruluğu | ±1 sınıf | Yoğun F1 | Zirve MAE |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for h in meta.get("horizons_min", []):
        m = metrics.get(str(h)) or metrics.get(h)
        if not m:
            continue
        mo, pe, pr = m.get("model", {}), m.get("persistence", {}), m.get("profile", {})
        lines.append(
            f"| {_hlabel(h)} | {_f(mo.get('mae_kmh'))} | {_f(pe.get('mae_kmh'))} | {_f(pr.get('mae_kmh'))} "
            f"| {_pct(mo.get('skill_vs_best_baseline'))} | {_pct(mo.get('class_acc'))} | {_pct(mo.get('class_within1'))} "
            f"| {_f(mo.get('jam_f1'), 3)} | {_f(mo.get('peak_mae_kmh'))} |"
        )
    oracle = [metrics[k].get("class_mapping_oracle_acc") for k in metrics if isinstance(metrics[k], dict)]
    oracle = [o for o in oracle if o is not None]
    lines += [
        "",
        "MAE: ortalama mutlak hata (km/h, 15 dk'lık medyan hız). Skill: en iyi baseline'a göre MAE iyileşmesi.",
        "Sınıf: TKM yoğunluk sınıfı (1 Açık · 2 Akıcı · 3 Yoğun · 4 Çok Yoğun). Yoğun F1: sınıf ≥ 3 tespiti.",
    ]
    if oracle:
        lines.append(
            f"Hız→sınıf eşlemesinin üst sınırı (gerçek hız ile): %{100 * float(np.mean(oracle)):.1f} sınıf doğruluğu."
        )
    return "\n".join(lines) + "\n"


def _hlabel(h: int) -> str:
    return f"{h} dk" if h < 60 else f"{h // 60} sa"


def _f(x, nd: int = 2) -> str:
    return "—" if x is None else f"{x:.{nd}f}"


def _pct(x) -> str:
    return "—" if x is None else f"%{100 * x:.1f}"
