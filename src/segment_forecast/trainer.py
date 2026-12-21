"""
Aylık segment tahmini trainer'ı (Faz 6c): son N günle yeni artefakt eğitir, aktif şampiyonla aynı backtest
örneklerinde karşılaştırır, yalnız belirgin iyiyse LATEST'e alır.

Karşılaştırma (evaluate_artifact):
  - Aday artefaktın backtest test örnekleri (refit öncesi model / persistence / profil tahminleri + gerçek)
    backtest_samples.parquet'te durur; şampiyon aynı (segment, origin) satırlarında yeniden tahmin edilir.
  - Şampiyon yalnız kendi data_end'inden (train_to) sonraki origin'lerde ölçülür; bu aralık
    trainer_min_decision_days'ten kısaysa karar yok (Faz 5b dersi: eğitim verisinde ölçülen şampiyon parlar).
  - Şampiyonun profili değerlendirme başlangıcına kadarki veriyle yenilenir (bellekte; diske yazılmaz).
  - Her iki taraf kendi meta.serving'indeki tahminciyle ölçülür; terfi = sunulan MAE'lerin ufuk ortalaması
    şampiyondan en az trainer_min_improvement iyi.
"""

from __future__ import annotations

import gc
import json
import logging
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

REDIS_KEY = "segfc:trainer:last"
# volatile-lru yalnız TTL'li anahtarı atar; aylık turu iki kez kaçırmaya yetecek kadar uzun
REDIS_TTL = timedelta(days=120)
STATE_FILE = "trainer_last.json"
SAMPLES_FILE = "backtest_samples.parquet"
SAMPLES_PER_HORIZON = 100_000

STATUS_RUNNING = "sürüyor"

DECISION_PROMOTE = "terfi"
DECISION_KEEP = "terfi yok"
DECISION_NONE = "karar yok"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ts(x) -> pd.Timestamp:
    t = pd.Timestamp(x)
    return t.tz_localize("UTC") if t.tz is None else t.tz_convert("UTC")


# ── Süreç ve bellek ───────────────────────────────────────────────────────────

def mem_available_gib(path: str = "/proc/meminfo") -> float | None:
    """Host'un MemAvailable'ı (konteynerde de host değeri görünür); Linux dışında None."""
    try:
        with open(path) as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 2**20
    except OSError:
        return None
    return None


def set_oom_score_adj(value: int = 1000, path: str = "/proc/self/oom_score_adj") -> bool:
    try:
        Path(path).write_text(str(value))
        return True
    except OSError:
        return False


def cgroup_peak_mb(path: str = "/sys/fs/cgroup/memory.peak") -> float | None:
    """Konteynerin (cgroup v2) tepe belleği; sayfa önbelleği dahil, mem_limit buna göre uygulanır."""
    try:
        return round(int(Path(path).read_text().strip()) / 2**20, 1)
    except (OSError, ValueError):
        return None


# ── Backtest örnekleri ────────────────────────────────────────────────────────

@dataclass
class TestSampleRecorder:
    """train(on_test=...) kancası: ufuk başına en çok per_horizon örnek tutar."""

    per_horizon: int = SAMPLES_PER_HORIZON
    seed: int = 7
    frames: dict[int, pd.DataFrame] = field(default_factory=dict)

    def __call__(self, h: int, seg_ids, origin_min, preds: dict, true_kmh) -> None:
        n = len(seg_ids)
        idx = np.arange(n)
        if n > self.per_horizon:
            idx = np.sort(np.random.default_rng(self.seed + int(h)).choice(n, self.per_horizon, replace=False))
        self.frames[int(h)] = pd.DataFrame({
            "h": np.full(len(idx), int(h), np.int16),
            "segment_id": np.asarray(seg_ids, np.int64)[idx],
            "origin_min": np.asarray(origin_min, np.int64)[idx],
            "true_kmh": np.asarray(true_kmh, np.float32)[idx],
            **{f"pred_{k}": np.asarray(v, np.float32)[idx] for k, v in preds.items()},
        })

    def frame(self) -> pd.DataFrame:
        return pd.concat([self.frames[h] for h in sorted(self.frames)], ignore_index=True)

    def save(self, d: Path) -> Path:
        from src.segment_forecast.model import update_manifest_entry

        path = Path(d) / SAMPLES_FILE
        self.frame().to_parquet(path, index=False)
        update_manifest_entry(d, SAMPLES_FILE)
        return path


# ── Karşılaştırma ─────────────────────────────────────────────────────────────

def eval_window(candidate_meta: dict, champion_meta: dict) -> tuple[pd.Timestamp, pd.Timestamp, float]:
    """Şampiyonun ölçülebileceği aralık: [max(adayın test_start'ı, şampiyonun data_end'i), adayın data_end'i)."""
    start = max(_ts(candidate_meta["test_start"]), _ts(champion_meta["data_end"]))
    end = _ts(candidate_meta["data_end"])
    return start, end, max(0.0, (end - start) / pd.Timedelta(days=1))


def _served_kind(meta: dict, h: int) -> str:
    return ((meta.get("serving") or {}).get(str(h)) or {}).get("kind") or "model"


def _mae(pred: np.ndarray, true: np.ndarray) -> float | None:
    ok = np.isfinite(pred) & np.isfinite(true)
    return float(np.mean(np.abs(pred[ok] - true[ok]))) if ok.any() else None


def decide(cand_mean: float | None, champ_mean: float | None, eval_days: float, min_days: int,
           min_improvement: float) -> tuple[str, str]:
    if eval_days < min_days:
        return DECISION_NONE, (f"şampiyonun eğitim sonrası verisi {eval_days:.1f} gün (< {min_days}); "
                               "eğitim verisinde ölçülen şampiyon kıyaslanamaz")
    if cand_mean is None or champ_mean is None:
        return DECISION_NONE, "ortak örnek yok (segment / zaman kesişimi boş)"
    gain = 1 - cand_mean / champ_mean if champ_mean > 0 else 0.0
    if gain >= min_improvement - 1e-9:
        return DECISION_PROMOTE, f"sunulan MAE ortalaması %{100 * gain:.1f} iyi (eşik %{100 * min_improvement:.0f})"
    return DECISION_KEEP, f"fark %{100 * gain:.1f} (< %{100 * min_improvement:.0f}); şampiyon kalır"


def score_champion(fc, store, samples: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp,
                   profile_window_days: int, min_day_hours: int) -> dict[int, dict]:
    """Şampiyonu [start, end) origin'li ortak örneklerde ölçer. Döner: ufuk → n, şampiyon/aday MAE'leri."""
    from src.segment_forecast.calendar import calendar_arrays
    from src.segment_forecast.features import FeatureContext
    from src.segment_forecast.model import model_ratio, persistence_ratio, profile_ratio
    from src.segment_forecast.profile import ProfileBank, to_ratio
    from src.segment_forecast.store import load_panel

    if fc.use_weather:
        raise ValueError(f"{fc.version}: hava özellikli şampiyon trainer'da ölçülemez")
    bm = fc.bin_minutes
    horizons = sorted(set(fc.horizons) & {int(h) for h in samples["h"].unique()})
    if not horizons:
        return {}
    fc.refresh_profile(store, end=start, window_days=profile_window_days, min_day_hours=min_day_hours)
    max_k = max(horizons) // bm
    panel = load_panel(store, start - pd.Timedelta(days=7, hours=1), end, bm, seg_ids=fc.seg_ids)
    ctx = FeatureContext(to_ratio(panel.speed, fc.art.statics.ff), panel.cc,
                         calendar_arrays(panel.times(extra=max_k), bm),
                         ProfileBank.single(fc.art.profile, panel.T + max_k),
                         fc.art.statics, fc.art.graph, bm, None)
    order = np.argsort(fc.seg_ids)
    sorted_ids = fc.seg_ids[order]
    t0_min = int(panel.t0.value // 60_000_000_000)
    start_min = int(start.value // 60_000_000_000)
    out: dict[int, dict] = {}
    for h in horizons:
        k = h // bm
        s = samples[(samples["h"] == h) & (samples["origin_min"] >= start_min)]
        seg = s["segment_id"].to_numpy(np.int64)
        pos = np.clip(np.searchsorted(sorted_ids, seg), 0, len(sorted_ids) - 1)
        oi = (s["origin_min"].to_numpy(np.int64) - t0_min) // bm
        ok = (sorted_ids[pos] == seg) & (oi >= 0) & (oi < panel.T)
        s, si, oi = s[ok], order[pos[ok]], oi[ok]
        if not len(s):
            out[h] = {"n": 0}
            continue
        f = ctx.build(si, oi, k, use_weather=False)
        ff = fc.art.statics.ff[si]
        champ = {"persistence": persistence_ratio(f) * ff, "profile": profile_ratio(f) * ff}
        X = np.column_stack([f[n] for n in fc.features]).astype(np.float32)
        champ["model"] = model_ratio(f, fc.art.boosters[h].predict(X)) * ff
        fc.art.boosters.pop(h, None)
        true = s["true_kmh"].to_numpy(np.float32)
        out[h] = {
            "n": int(len(s)),
            "champion": {kind: _mae(v, true) for kind, v in champ.items()},
            "candidate": {kind: _mae(s[f"pred_{kind}"].to_numpy(np.float32), true)
                          for kind in ("model", "persistence", "profile")},
        }
        del f, X, champ
        gc.collect()
    return out


def summarize(per_h: dict[int, dict], cand_meta: dict, champ_meta: dict) -> dict:
    rows, cand_vals, champ_vals = {}, [], []
    for h, r in sorted(per_h.items()):
        if not r.get("n"):
            continue
        ck, sk = _served_kind(cand_meta, h), _served_kind(champ_meta, h)
        c, s = r["candidate"].get(ck), r["champion"].get(sk)
        rows[str(h)] = {"n": r["n"], "candidate_kind": ck, "candidate_mae": c, "champion_kind": sk,
                        "champion_mae": s, "candidate_all": r["candidate"], "champion_all": r["champion"]}
        if c is not None and s is not None:
            cand_vals.append(c)
            champ_vals.append(s)
    return {
        "per_horizon": rows,
        "candidate_mean": float(np.mean(cand_vals)) if cand_vals else None,
        "champion_mean": float(np.mean(champ_vals)) if champ_vals else None,
    }


@dataclass
class Evaluation:
    decision: str
    reason: str
    candidate: str
    champion: str | None
    eval_from: str | None = None
    eval_to: str | None = None
    eval_days: float | None = None
    summary: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "decision": self.decision, "reason": self.reason, "candidate": self.candidate,
            "champion": self.champion, "eval_from": self.eval_from, "eval_to": self.eval_to,
            "eval_days": None if self.eval_days is None else round(self.eval_days, 2),
            "candidate_mae": self.summary.get("candidate_mean"), "champion_mae": self.summary.get("champion_mean"),
            "per_horizon": self.summary.get("per_horizon", {}),
        }


def evaluate_artifact(root: Path, candidate: str, champion: str | None, store, *, profile_window_days: int,
                      min_decision_days: int, min_improvement: float) -> Evaluation:
    from src.segment_forecast.inference import SegmentForecaster

    root = Path(root)
    cand_meta = json.loads((root / candidate / "meta.json").read_text(encoding="utf-8"))
    if champion is None:
        return Evaluation(DECISION_PROMOTE, "aktif şampiyon yok (ilk artefakt)", candidate, None)
    if champion == candidate:
        return Evaluation(DECISION_NONE, "aday zaten aktif sürüm", candidate, champion)
    champ_meta = json.loads((root / champion / "meta.json").read_text(encoding="utf-8"))
    start, end, days = eval_window(cand_meta, champ_meta)
    ev = Evaluation(DECISION_NONE, "", candidate, champion, str(start), str(end), days)
    if days < min_decision_days:
        ev.decision, ev.reason = decide(None, None, days, min_decision_days, min_improvement)
        return ev
    samples_path = root / candidate / SAMPLES_FILE
    if not samples_path.exists():
        ev.reason = f"{SAMPLES_FILE} yok (aday trainer dışında eğitilmiş); karşılaştırma yapılamaz"
        return ev
    samples = pd.read_parquet(samples_path)
    fc = SegmentForecaster.load(root, champion)
    min_hours = int((cand_meta.get("config") or {}).get("min_day_hours", 20))
    per_h = score_champion(fc, store, samples, start, end, profile_window_days, min_hours)
    del fc, samples
    gc.collect()
    ev.summary = summarize(per_h, cand_meta, champ_meta)
    ev.decision, ev.reason = decide(ev.summary["candidate_mean"], ev.summary["champion_mean"], days,
                                    min_decision_days, min_improvement)
    return ev


# ── Rapor ve durum ────────────────────────────────────────────────────────────

def _f(x, nd: int = 2) -> str:
    return "—" if x is None else f"{x:.{nd}f}"


def format_geometry(geo: dict | None) -> str:
    if not geo:
        return "—"
    source = {"db": "DB'den (segment_geometry)", "dosya": f"var olan dosya ({geo.get('file_mtime')}; DB'den "
              f"alınamadı: {geo.get('error')})", "yok": "yok — grafsız (--allow-no-geometry)"}[geo["source"]]
    if geo.get("segments"):
        return f"{source}; {geo.get('segments_with_geometry') or 0:,}/{geo['segments']:,} segmentin geometrisi var"
    return source


def format_trainer_section(state: dict) -> str:
    ev = state.get("evaluation") or {}
    lines = [
        "", f"## Trainer kararı ({state['run_at'][:16].replace('T', ' ')} UTC)", "",
        f"- Karar: **{ev.get('decision')}** — {ev.get('reason')}",
        f"- Şampiyon: {ev.get('champion') or '—'} · aday: {ev.get('candidate')}",
    ]
    if ev.get("eval_from"):
        lines.append(f"- Değerlendirme: {ev['eval_from'][:16]} → {ev['eval_to'][:16]} ({_f(ev.get('eval_days'), 1)} "
                     "gün; şampiyonun eğitim verisinden sonrası, adayın backtest örnekleri)")
    lines += [
        f"- Geometri: {format_geometry(state.get('geometry'))}",
        f"- Veri: son {state.get('days')} gün, eğitim örneği ≤ {state.get('max_train_rows'):,} / ufuk",
        f"- Tepe RSS {_f(state.get('peak_rss_mb'), 0)} MB · cgroup tepe {_f(state.get('cgroup_peak_mb'), 0)} MB · "
        f"süre {_f((state.get('duration_s') or 0) / 60, 0)} dk · başta MemAvailable "
        f"{_f(state.get('mem_available_gib'), 1)} GiB",
    ]
    rows = ev.get("per_horizon") or {}
    if rows:
        lines += ["", "| Ufuk | n | Aday (sunulan) | Şampiyon (sunulan) | Fark |", "|---|---:|---:|---:|---:|"]
        for h, r in rows.items():
            c, s = r.get("candidate_mae"), r.get("champion_mae")
            diff = f"%{100 * (1 - c / s):+.1f}" if c is not None and s else "—"
            lines.append(f"| {h} dk | {r['n']:,} | {_f(c)} ({r['candidate_kind']}) | {_f(s)} ({r['champion_kind']}) "
                         f"| {diff} |")
        lines.append(f"| **Ortalama** | | **{_f(ev.get('candidate_mae'))}** | **{_f(ev.get('champion_mae'))}** | |")
    return "\n".join(lines) + "\n"


def append_report(d: Path, state: dict) -> None:
    from src.segment_forecast.model import update_manifest_entry

    path = Path(d) / "report.md"
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    path.write_text(old + format_trainer_section(state), encoding="utf-8")
    update_manifest_entry(d, "report.md")


def read_state_file(root: Path) -> dict | None:
    try:
        return json.loads((Path(root) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_state_file(root: Path, state: dict) -> None:
    path = Path(root) / STATE_FILE
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(path)


async def read_state(redis: Any, root: Path) -> dict | None:
    """Redis'teki son tur; anahtar yoksa (TTL / eviction / Redis yeniden kuruldu) dosyadaki kopya."""
    raw = None
    if redis is not None:
        try:
            raw = await redis.get(REDIS_KEY)
        except Exception as exc:
            logger.warning("trainer durumu Redis'ten okunamadı: %s", type(exc).__name__)
    if raw:
        try:
            return json.loads(raw)
        except ValueError:
            pass
    return read_state_file(root)


async def drop_idle_connections(redis: Any) -> None:
    """Saatlerce süren eğitimde boşta kalan bağlantı kopmuş olabilir; sonraki komut yeni bağlantı açsın."""
    try:
        await redis.connection_pool.disconnect()
    except Exception:
        pass


async def save_state(redis: Any, root: Path, state: dict) -> None:
    write_state_file(root, state)
    if redis is None:
        return
    try:
        await redis.set(REDIS_KEY, json.dumps(state, ensure_ascii=False, default=str),
                        ex=int(REDIS_TTL.total_seconds()))
    except Exception as exc:
        logger.warning("trainer durumu Redis'e yazılamadı (dosyada var): %s", type(exc).__name__)


def last_ok_reference(state: dict | None, active_meta: dict | None) -> tuple[datetime | None, str]:
    """Bayatlık referansı: son başarılı trainer turu; hiç yoksa aktif artefaktın oluşturulma anı."""
    if state and state.get("last_ok_at"):
        return datetime.fromisoformat(state["last_ok_at"]), "trainer"
    if active_meta and active_meta.get("created_at"):
        return datetime.fromisoformat(active_meta["created_at"]), "artifact"
    return None, ""


# ── Geometri ve sürüm temizliği ─────────────────────────────────────────────

def export_geometry(db, out: Path, connect_timeout: int = 10) -> int:
    """segment_geometry tablosunu JSON'a atomik yaz (yarım dosya kalmasın). Boş tablo hata sayılır: var olan
    dosyanın üstüne boş liste yazılmasın."""
    import psycopg2

    conn = psycopg2.connect(host=db.host, port=db.port, dbname=db.name, user=db.user, password=db.password,
                            connect_timeout=connect_timeout)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT segment_id, coordinates, district FROM segment_geometry ORDER BY segment_id")
            rows = [{"segment_id": r[0], "coordinates": r[1], "district": r[2]} for r in cur.fetchall()]
    finally:
        conn.close()
    if not rows:
        raise ValueError("segment_geometry tablosu boş")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(rows), encoding="utf-8")
    tmp.replace(out)
    return len(rows)


def _geometry_file_segments(path: Path) -> int | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(raw, dict):
        raw = raw.get("segments") or []
    return len(raw) or None


def prepare_geometry(db, path: Path, export: Callable[..., int] = export_geometry) -> dict:
    """Önce DB'den yaz; olmazsa var olan dosya. Döner: source = db | dosya | yok (+ file_segments, error)."""
    path = Path(path)
    try:
        return {"source": "db", "path": str(path), "file_segments": export(db, path)}
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc).strip()[:200]}"
    n = _geometry_file_segments(path) if path.exists() else None
    if n:
        mtime = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="minutes")
        return {"source": "dosya", "path": str(path), "file_segments": n, "file_mtime": mtime, "error": error}
    return {"source": "yok", "path": str(path), "error": error}


def prune_versions(root: Path, keep: set[str], recent: int) -> list[str]:
    """En yeni `recent` sürüm (meta.json created_at) + `keep` dışındakileri sil. meta.json'u olmayan klasöre
    dokunulmaz (sürüm değil ya da yarım). B2 yedekleri ayrı; burada yalnız yerel kopya silinir."""
    root = Path(root)
    versions = []
    for d in root.iterdir():
        meta = d / "meta.json"
        if not d.is_dir() or not meta.exists():
            continue
        try:
            created = json.loads(meta.read_text(encoding="utf-8")).get("created_at") or ""
        except (OSError, ValueError):
            created = ""
        versions.append((created, d.name))
    versions.sort(reverse=True)
    protected = {k for k in keep if k} | {name for _, name in versions[:recent]}
    removed = []
    for _, name in versions:
        if name not in protected:
            shutil.rmtree(root / name)
            removed.append(name)
    return removed


# ── Tur ───────────────────────────────────────────────────────────────────────

@dataclass
class TrainerOptions:
    days: int
    max_train_rows: int
    threads: int
    min_mem_gib: float
    min_decision_days: int
    min_improvement: float
    no_backup: bool = False
    skip_mem_check: bool = False
    once_per_month: bool = False
    allow_no_geometry: bool = False
    keep_versions: int = 3
    version: str | None = None
    train_overrides: dict = field(default_factory=dict)


def ok_this_month(state: dict | None, now: datetime) -> bool:
    if not state or not state.get("last_ok_at"):
        return False
    last = datetime.fromisoformat(state["last_ok_at"]).astimezone(timezone.utc)
    return (last.year, last.month) == (now.year, now.month)


def options_from_settings(seg) -> TrainerOptions:
    return TrainerOptions(
        days=seg.trainer_days, max_train_rows=seg.trainer_max_train_rows, threads=seg.trainer_threads,
        min_mem_gib=seg.trainer_min_mem_gib, min_decision_days=seg.trainer_min_decision_days,
        min_improvement=seg.trainer_min_improvement, keep_versions=seg.trainer_keep_versions,
    )


def _level_title(state: dict):
    from src.infrastructure.notify.base import Level

    if state["status"] == "atlandı":
        if (state.get("geometry") or {}).get("source") == "yok":
            return Level.WARNING, "Segment trainer atlandı — geometri yok"
        return Level.WARNING, "Segment trainer atlandı"
    if state["status"] == "hata":
        return Level.WARNING, "Segment trainer başarısız"
    return Level.INFO, f"Segment trainer: {(state.get('evaluation') or {}).get('decision')}"


def _detail(state: dict) -> str:
    if state["status"] != "tamam":
        return state.get("reason") or ""
    ev = state.get("evaluation") or {}
    parts = [ev.get("reason") or ""]
    if ev.get("candidate_mae") is not None:
        parts.append(f"MAE aday {_f(ev['candidate_mae'])} · şampiyon {_f(ev.get('champion_mae'))} km/s")
    parts.append(f"aktif: {state.get('active')}")
    parts.append(f"geometri: {format_geometry(state.get('geometry'))}")
    if state.get("backup"):
        parts.append(f"B2: {state['backup']}")
    parts.append(f"tepe RSS {_f(state.get('peak_rss_mb'), 0)} MB, {_f((state.get('duration_s') or 0) / 60, 0)} dk")
    return "; ".join(p for p in parts if p)


async def run_trainer(settings, opts: TrainerOptions, *, redis: Any = None, alerts: Any = None,
                      backup: Any = None, now: datetime | None = None,
                      geometry_export: Callable[..., int] = export_geometry) -> dict:
    """Tek tur. Döner: durum sözlüğü (Redis segfc:trainer:last ve <artifacts_dir>/trainer_last.json'a da yazılır)."""
    from src.infrastructure.notify.base import Level
    from src.segment_forecast.model import TrainConfig, activate_version, peak_rss_mb, train
    from src.segment_forecast.store import BinStore
    from src.services.segment_forecast_worker import active_version, backup_segment_artifact

    seg = settings.segment_forecast
    root = Path(seg.artifacts_dir)
    root.mkdir(parents=True, exist_ok=True)
    t_start = time.time()
    now = now or _utcnow()
    previous = await read_state(redis, root)
    if opts.once_per_month and ok_this_month(previous, now):
        # timer ayın 2–8'i Salı–Cumartesi her gün tetikler; ilk başarılı turdan sonrakiler iz bırakmaz
        logger.info("trainer: bu ay başarılı tur var (%s) — çıkılıyor", previous["last_ok_at"])
        return {"status": "gerek yok", "last_ok_at": previous["last_ok_at"]}
    state: dict[str, Any] = {
        "run_at": now.isoformat(), "status": "tamam", "days": opts.days, "max_train_rows": opts.max_train_rows,
        "oom_score_adj": set_oom_score_adj(1000), "mem_available_gib": mem_available_gib(),
        "last_ok_at": (previous or {}).get("last_ok_at"),
    }

    async def finish() -> dict:
        state["duration_s"] = round(time.time() - t_start, 1)
        state["peak_rss_mb"] = peak_rss_mb()
        state["cgroup_peak_mb"] = cgroup_peak_mb()
        if state["status"] == "tamam":
            state["last_ok_at"] = now.isoformat()
        await save_state(redis, root, state)
        if alerts is not None:
            level, title = _level_title(state)
            try:
                await alerts.notify_event(level, title, _detail(state))
            except Exception as exc:
                logger.warning("trainer bildirimi gönderilemedi: %s", type(exc).__name__)
        logger.info("trainer: %s", json.dumps({k: state.get(k) for k in (
            "status", "active", "duration_s", "peak_rss_mb", "cgroup_peak_mb")}, default=str))
        return state

    avail = state["mem_available_gib"]
    if not opts.skip_mem_check and avail is not None and avail < opts.min_mem_gib:
        state["status"] = "atlandı"
        state["reason"] = (f"MemAvailable {avail:.2f} GiB < {opts.min_mem_gib} GiB (Pi'de swap yok); tur atlandı. "
                           "Bellek boşalınca elle: docs/ops.md \"Aylık trainer\"")
        return await finish()

    if previous and previous.get("status") == STATUS_RUNNING and alerts is not None:
        try:
            await alerts.notify_event(
                Level.WARNING, "Segment trainer'ın önceki turu yarıda kaldı",
                f"{previous.get('run_at')} turu durum yazamadan bitti: büyük olasılıkla OOM (mem_limit 3,5 GiB) ya da "
                "konteyner durduruldu. journalctl -u traffic-segfc-trainer; sürerse SEGFC_TRAINER_MAX_TRAIN_ROWS'u "
                "düşürün (docs/ops.md \"Aylık trainer\").",
            )
        except Exception as exc:
            logger.warning("trainer bildirimi gönderilemedi: %s", type(exc).__name__)

    geo = prepare_geometry(settings.db, Path(seg.geometry_path), geometry_export)
    state["geometry"] = geo
    if geo["source"] == "yok" and not opts.allow_no_geometry:
        # grafsız aday komşuluk / uzunluk özelliklerinden yoksun: şampiyona karşı yapısal dezavantajlı başlar
        state["status"] = "atlandı"
        state["reason"] = (f"geometri yok: DB'den alınamadı ({geo['error']}) ve {geo['path']} yok. Grafsız eğitim "
                           "yalnız --allow-no-geometry ile (docs/ops.md \"Aylık trainer\")")
        return await finish()
    if geo["source"] == "dosya" and alerts is not None:
        try:
            await alerts.notify_event(
                Level.WARNING, "Segment geometrisi DB'den alınamadı",
                f"{geo['error']}. Var olan dosyayla devam: {geo['path']} ({geo['file_segments']} segment, "
                f"{geo['file_mtime']}).",
            )
        except Exception as exc:
            logger.warning("trainer bildirimi gönderilemedi: %s", type(exc).__name__)
    if geo["source"] == "yok":
        logger.warning("trainer: geometri yok, --allow-no-geometry ile grafsız eğitiliyor")
    champion = active_version(root)
    state["champion"] = champion
    # süreç öldürülürse (OOM) bu kayıt kalır: sonraki tur ve monitor yarıda kaldığını görür
    await save_state(redis, root, {**state, "status": STATUS_RUNNING,
                                   "reason": "tur sürüyor ya da durum yazamadan bitti (OOM / durdurma)"})
    try:
        store = BinStore(seg.bins_dir)
        days = store.days()
        if not days:
            raise ValueError(f"Bin deposu boş: {seg.bins_dir}")
        end = pd.Timestamp(days[-1], tz="UTC") + pd.Timedelta(days=1)
        start = end - pd.Timedelta(days=opts.days)
        cfg = TrainConfig(**{
            "horizons_min": list(seg.horizons), "max_train_rows": opts.max_train_rows, "num_threads": opts.threads,
            "profile_window_days": seg.profile_window_days, "n_classes": 5, **opts.train_overrides,
        })
        geometry = geo["path"] if geo["source"] != "yok" else None
        recorder = TestSampleRecorder()
        version = opts.version or now.strftime("v%Y%m%d_%H%M")
        art, _ = train(store, root, cfg, geometry, start, end, version=version, make_latest=False,
                       on_test=recorder)
        state["version"] = art.version
        state["train_seconds"] = art.meta.get("train_seconds")
        state["train_peak_rss_mb"] = art.meta.get("peak_rss_mb")
        geo["segments"] = art.meta.get("n_segments")
        geo["segments_with_geometry"] = art.meta.get("geometry_segments")
        d = root / art.version
        del art
        gc.collect()
        if redis is not None:
            await drop_idle_connections(redis)
        recorder.save(d)
        recorder.frames.clear()
        ev = evaluate_artifact(root, version, champion, store, profile_window_days=seg.profile_window_days,
                               min_decision_days=opts.min_decision_days, min_improvement=opts.min_improvement)
        state["evaluation"] = ev.as_dict()
        state["peak_rss_mb"] = peak_rss_mb()
        state["cgroup_peak_mb"] = cgroup_peak_mb()
        state["duration_s"] = round(time.time() - t_start, 1)
        append_report(d, state)
        state["active"] = champion
        if ev.decision == DECISION_PROMOTE:
            problems = activate_version(root, version)
            if problems:
                raise RuntimeError(f"{version} etkinleştirilemedi: {'; '.join(problems)[:300]}")
            state["active"] = version
            if opts.no_backup:
                state["backup"] = "atlandı (--no-backup)"
            else:
                res = await backup_segment_artifact({}, version, backup=backup)
                state["backup"] = (res or {}).get("status") or "atlandı (ARCHIVE_ENABLED=false)"
    except Exception as exc:
        logger.exception("trainer başarısız")
        state["status"] = "hata"
        state["reason"] = f"{type(exc).__name__}: {str(exc)[:400]}. LATEST değişmedi ({champion})."
        state["active"] = active_version(root)
    try:
        state["pruned"] = prune_versions(root, {active_version(root), champion, state.get("version")},
                                         opts.keep_versions)
        if state["pruned"]:
            logger.info("trainer: eski sürümler silindi (B2 yedekleri duruyor): %s", ", ".join(state["pruned"]))
    except Exception as exc:
        logger.warning("trainer: sürüm temizliği başarısız: %s", exc)
    return await finish()
