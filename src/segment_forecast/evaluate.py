"""
Doğruluk metrikleri, baseline'lar ve ufuk başına sunum seçimi.

Her ufuk için test döneminde (eğitimde hiç görülmemiş son N gün) şu tahminler karşılaştırılır:
    model        : LightGBM
    persistence  : "şu an nasılsa öyle kalır" (son geçerli değer; yoksa profil)
    profile      : tarihsel haftalık profil ("bu saatte genelde böyle"; resmi tatil ve arife Pazar)

Metrikler (hız km/h ve TKM sınıfı üzerinden; 1 Serbest · 2 Açık · 3 Akıcı · 4 Yoğun · 5 Çok Yoğun):
    mae_kmh, rmse_kmh, mape (≥ 5 km/h hedeflerde), class_acc (birebir sınıf), macro_f1 (üretilebilen sınıfların
    F1 ortalaması), class_within1 (±1 sınıf), jam_precision/recall/f1 (sınıf ≥ JAM_MIN_CLASS = "yoğun"),
    skill_vs_best_baseline = 1 − MAE_model / min(MAE_persistence, MAE_profile)
Kırılımlar: yoğun saat (hafta içi 07–10 ve 17–20 yerel), yoğun olmayan (gerçek sınıf 1–3) ve yoğun
(gerçek sınıf 4–5). Genel MAE yoğun olmayan dilimin ağırlığıyla iyi görünür; yoğun dilim ayrıca raporlanır.

Sunum: her ufukta model, en iyi baseline'dan MAE'de en az SERVE_MIN_GAIN iyi değilse baseline sunulur.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

PEAK_SLOTS_LOCAL = [(7 * 60, 10 * 60), (17 * 60, 20 * 60)]
PREDICTORS = ("model", "persistence", "profile")
BASELINES = ("persistence", "profile")
SERVE_MIN_GAIN = 0.02
CLASSES = (1, 2, 3, 4)
# Yoğun = TKM 4 Yoğun + 5 Çok Yoğun (İBB canlı haritasının eşlemesi, Faz 6b raporu). 2026-12-21'e kadar ≥ 3'tü:
# jam_min_class'ı olmayan eski artefakt meta'sı ve o tarihten önceki segment_forecast_metrics satırları ≥ 3'le.
JAM_MIN_CLASS = 4
SLICES = ("peak", "free", "jam")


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


def macro_f1(p: np.ndarray, t: np.ndarray, classes: tuple[int, ...] = CLASSES) -> float | None:
    """Modelin üretebildiği sınıflardan (eşik sayısı + 1; eski artefaktlarda 1–4) gerçekte ya da tahminde
    görülenlerin F1 ortalaması. Üretilemeyen sınıf (ör. 4 sınıflı artefaktta TKM'nin 5'i) ortalamaya girmez;
    doğrulukta yanlış, yoğun (≥ JAM_MIN_CLASS) kırılımında yoğun sayılır."""
    f1s = []
    for c in classes:
        pc_, tc_ = p == c, t == c
        denom = int(pc_.sum()) + int(tc_.sum())
        if denom:
            f1s.append(2 * int((pc_ & tc_).sum()) / denom)
    return _safe(np.mean(f1s)) if f1s else None


def class_metrics(pred_cls: np.ndarray, true_cls: np.ndarray, classes: tuple[int, ...] = CLASSES) -> dict:
    ok = (pred_cls > 0) & (true_cls > 0)
    p, t = pred_cls[ok].astype(int), true_cls[ok].astype(int)
    if len(t) == 0:
        return {"n_cls": 0}
    pj, tj = p >= JAM_MIN_CLASS, t >= JAM_MIN_CLASS
    tp = int((pj & tj).sum())
    prec = tp / max(int(pj.sum()), 1)
    rec = tp / max(int(tj.sum()), 1)
    f1 = 2 * prec * rec / max(prec + rec, 1e-9)
    return {
        "n_cls": int(len(t)),
        "class_acc": _safe(np.mean(p == t)),
        "macro_f1": macro_f1(p, t, classes),
        "class_within1": _safe(np.mean(np.abs(p - t) <= 1)),
        "jam_share_true": _safe(tj.mean()),
        "jam_precision": _safe(prec) if pj.any() else None,
        "jam_recall": _safe(rec) if tj.any() else None,
        "jam_f1": _safe(f1) if (pj.any() or tj.any()) else None,
    }


def peak_mask(slot_t: np.ndarray, bin_minutes: int, dow_t: np.ndarray | None = None) -> np.ndarray:
    """Yerel 07–10 ve 17–20; dow_t verilirse yalnız hafta içi (tatil/arife dow=6 sayıldığı için dışarıda)."""
    minute = slot_t.astype(int) * bin_minutes
    m = np.zeros(len(slot_t), dtype=bool)
    for lo, hi in PEAK_SLOTS_LOCAL:
        m |= (minute >= lo) & (minute < hi)
    if dow_t is not None:
        m &= np.asarray(dow_t) < 5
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
    dow_t: np.ndarray | None = None,
    classes: tuple[int, ...] = CLASSES,
) -> dict:
    out: dict = {}
    masks = {
        "peak": peak_mask(slot_t, bin_minutes, dow_t),
        "free": (true_cls > 0) & (true_cls < JAM_MIN_CLASS),
        "jam": true_cls >= JAM_MIN_CLASS,
    }
    for name in pred:
        m = regression_metrics(pred[name], true_kmh)
        m.update(class_metrics(pred_cls[name], true_cls, classes))
        for label, mask in masks.items():
            sub = regression_metrics(pred[name][mask], true_kmh[mask])
            m[f"{label}_mae_kmh"] = sub.get("mae_kmh")
            m[f"{label}_n"] = sub.get("n", 0)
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
        base = [out[b]["mae_kmh"] for b in BASELINES if b in out and out[b].get("mae_kmh")]
        if base and out["model"].get("mae_kmh"):
            out["model"]["skill_vs_best_baseline"] = _safe(1 - out["model"]["mae_kmh"] / min(base))
    if oracle_cls is not None:
        ok = (oracle_cls > 0) & (true_cls > 0)
        out["class_mapping_oracle_acc"] = _safe(np.mean(oracle_cls[ok] == true_cls[ok])) if ok.any() else None
    return out


def select_serving(metrics: dict, min_gain: float = SERVE_MIN_GAIN) -> dict[str, dict]:
    """Ufuk başına sunulacak tahminci. Model, en iyi baseline'dan MAE'de en az min_gain iyiyse sunulur;
    değilse (ya da modelin MAE'si yoksa) en iyi baseline. Baseline ölçülemediyse model."""
    out: dict[str, dict] = {}
    for h, m in metrics.items():
        if not isinstance(m, dict):
            continue
        maes = {n: (m.get(n) or {}).get("mae_kmh") for n in PREDICTORS}
        bases = {n: maes[n] for n in BASELINES if maes[n] is not None}
        best = min(bases, key=bases.get) if bases else None
        model_mae = maes["model"]
        gain = None
        if best is not None and model_mae is not None and bases[best]:
            gain = 1 - model_mae / bases[best]
        if model_mae is not None and (best is None or (gain is not None and gain >= min_gain)):
            kind = "model"
        else:
            kind = best or "profile"
        out[str(h)] = {
            "kind": kind,
            "mae_kmh": maes.get(kind),
            "model_mae_kmh": model_mae,
            "best_baseline": best,
            "best_baseline_mae_kmh": bases.get(best) if best else None,
            "gain_vs_best_baseline": round(gain, 4) if gain is not None else None,
        }
    return out


# ── Rapor ────────────────────────────────────────────────────────────────────

_NAMES_TR = {"model": "model", "persistence": "persistence", "profile": "profil"}


def format_report(metrics: dict, meta: dict) -> str:
    """Markdown özet raporu (Türkçe). Faz raporuna ve PR açıklamasına aynen girer."""
    horizons = [h for h in meta.get("horizons_min", []) if (metrics.get(str(h)) or metrics.get(h))]
    serving = meta.get("serving") or {}
    min_gain = meta.get("serve_min_gain", SERVE_MIN_GAIN)
    classes = [int(c) for c in meta.get("classes") or CLASSES]
    jam_min = int(meta.get("jam_min_class") or 3)
    lines = [
        "# Segment Trafik Tahmini — Backtest Raporu",
        "",
        f"- Model sürümü: `{meta.get('version')}`",
        f"- Veri: {_days(meta.get('data_start'), meta.get('data_end'))} (UTC günleri) · "
        f"{meta.get('n_segments')} segment · panel kapsaması {_pct(meta.get('coverage'))}",
    ]
    if meta.get("train_start"):
        lines.append(
            f"- Eğitim: {_days(meta.get('train_start'), meta.get('val_start'))} — "
            f"{meta.get('train_days')} gün; ilk {meta.get('min_history_days')} gün yalnız profil geçmişi, eğitim "
            f"örnekleri {meta.get('train_origin_days')} günden (hedefi doğrulamadan önce biten origin'ler)"
        )
    lines += [
        f"- Doğrulama (erken durdurma): {_days(meta.get('val_start'), meta.get('test_start'))} · "
        f"test: {_days(meta.get('test_start'), meta.get('data_end'))} (eğitimde görülmedi)",
    ]
    excluded = meta.get("excluded_days") or []
    lines.append(
        f"- Çıkarılan parça günler (< {meta.get('min_day_hours', 20)} saat; eğitim, profil ve backtest dışı): "
        + (", ".join(f"{d['day']} ({d['hours']} saat)" for d in excluded) if excluded else "yok")
    )
    if meta.get("refit"):
        lines.append("- Üretim modeli: aynı ayarlarla tüm veriyle yeniden eğitildi (test iterasyon sayısı × 1,1)")
    lines += [
        f"- Süre: {_duration(meta.get('train_seconds'))} · tepe bellek (RSS): "
        f"{_f(meta.get('peak_rss_mb'), 0)} MB · hava özelliği: {'var' if meta.get('use_weather') else 'yok'}",
        f"- Bin: {meta.get('bin_minutes')} dk · ufuklar: {', '.join(_hlabel(h) for h in horizons)}",
        f"- Sunum kuralı: model, en iyi baseline'dan MAE'de en az %{100 * min_gain:.0f} iyi değilse o ufukta "
        "baseline sunulur (seçim artefakt meta'sında, `/segments/forecast/meta` → `serving`).",
        "",
        "## Ufuk bazında MAE (km/s, test dönemi)",
        "",
        "| Ufuk | Model | Persistence | Profil | Model kazancı* | Sunulan |",
        "|---|---|---|---|---|---|",
    ]
    for h in horizons:
        m = metrics.get(str(h)) or metrics.get(h)
        sv = serving.get(str(h)) or {}
        lines.append(
            f"| {_hlabel(h)} | {_mae(m, 'model')} | {_mae(m, 'persistence')} | {_mae(m, 'profile')} "
            f"| {_pct(sv.get('gain_vs_best_baseline'))} | {_NAMES_TR.get(sv.get('kind'), '—')} |"
        )
    lines += [
        "",
        "\\* 1 − MAE_model / en iyi baseline MAE'si.",
        "",
        f"## Sınıf doğruluğu ve makro-F1 (üretilebilen sınıflar {classes[0]}–{classes[-1]}, test dönemi)",
        "",
        "| Ufuk | Doğruluk model | Doğruluk persistence | Doğruluk profil "
        "| Makro-F1 model | Makro-F1 persistence | Makro-F1 profil |",
        "|---|---|---|---|---|---|---|",
    ]
    for h in horizons:
        m = metrics.get(str(h)) or metrics.get(h)
        lines.append(
            f"| {_hlabel(h)} | " + " | ".join(_pct(_get(m, n, "class_acc")) for n in PREDICTORS) + " | "
            + " | ".join(_f(_get(m, n, "macro_f1"), 3) for n in PREDICTORS) + " |"
        )
    lines += [
        "",
        "## Yoğun saatler (hafta içi 07–10 ve 17–20, TR) — MAE km/s",
        "",
        "| Ufuk | Model | Persistence | Profil | Örnek |",
        "|---|---|---|---|---|",
    ]
    for h in horizons:
        m = metrics.get(str(h)) or metrics.get(h)
        lines.append(
            f"| {_hlabel(h)} | " + " | ".join(_f(_get(m, n, "peak_mae_kmh")) for n in PREDICTORS)
            + f" | {_int(_get(m, 'model', 'peak_n'))} |"
        )
    lines += [
        "",
        f"## Yoğun olmayan (gerçek sınıf 1–{jam_min - 1}) ve yoğun (gerçek sınıf {jam_min}–5) — MAE km/s",
        "",
        "| Ufuk | Yoğun olmayan model | Yoğun olmayan persistence | Yoğun olmayan profil "
        "| Yoğun model | Yoğun persistence | Yoğun profil | Yoğun payı |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for h in horizons:
        m = metrics.get(str(h)) or metrics.get(h)
        free_n, jam_n = _get(m, "model", "free_n") or 0, _get(m, "model", "jam_n") or 0
        share = jam_n / (free_n + jam_n) if free_n + jam_n else None
        lines.append(
            f"| {_hlabel(h)} | " + " | ".join(_f(_get(m, n, "free_mae_kmh")) for n in PREDICTORS) + " | "
            + " | ".join(_f(_get(m, n, "jam_mae_kmh")) for n in PREDICTORS) + f" | {_pct(share)} |"
        )
    oracle = [metrics[k].get("class_mapping_oracle_acc") for k in metrics if isinstance(metrics[k], dict)]
    oracle = [o for o in oracle if o is not None]
    lines += [
        "",
        "MAE: ortalama mutlak hata (km/s, 15 dk'lık medyan hız). Persistence: origin bin'inin hızı (yoksa son "
        "1 saatteki son değer, o da yoksa profil). Profil: son 56 günün haftalık profili (sızıntısız, blok blok).",
        "Sınıf: TKM yoğunluk sınıfı (1 Serbest · 2 Açık · 3 Akıcı · 4 Yoğun · 5 Çok Yoğun; İBB canlı haritasının "
        "eşlemesi); tahmin edilen hız segmentin "
        "öğrenilmiş eşikleriyle sınıfa çevrilir. Makro-F1: modelin üretebildiği sınıflarda sınıf başına F1'in "
        "ortalaması (az görülen yoğun sınıflar doğrulukta kaybolmasın diye)."
        + (f" TKM 5. sınıf da döndürür: bu model en çok {classes[-1]} tahmin eder, üretemediği sınıflar doğrulukta "
           "yanlış, makro-F1'de yok, yoğun kırılımında yoğun sayılır." if classes[-1] < 5 else ""),
    ]
    if oracle:
        lines.append(
            f"Hız→sınıf eşlemesinin üst sınırı (gerçek hız ile): %{100 * float(np.mean(oracle)):.1f} sınıf doğruluğu."
        )
    return "\n".join(lines) + "\n"


def _get(m: dict | None, name: str, key: str):
    return ((m or {}).get(name) or {}).get(key)


def _mae(m: dict | None, name: str) -> str:
    return _f(_get(m, name, "mae_kmh"))


def _days(start, end) -> str:
    if not start or not end:
        return "—"
    s, e = pd.Timestamp(start), pd.Timestamp(end) - pd.Timedelta(microseconds=1)
    return f"{s.date().isoformat()} → {e.date().isoformat()}"


def _duration(seconds) -> str:
    if seconds is None:
        return "—"
    return f"{seconds / 60:.1f} dk" if seconds >= 60 else f"{seconds:.0f} sn"


def _hlabel(h: int) -> str:
    return f"{h} dk" if h < 60 else f"{h // 60} sa"


def _int(x) -> str:
    return "—" if x is None else f"{int(x):,}".replace(",", ".")


def _f(x, nd: int = 2) -> str:
    return "—" if x is None else f"{x:.{nd}f}"


def _pct(x) -> str:
    return "—" if x is None else f"%{100 * x:.1f}"
