"""
Tüm segmentler için canlı trafik tahmini — ARQ job'ları.

Job'lar (zamanlamalar job_manager.py'de):
  aggregate_segment_bins      :01 :16 :31 :46  segment_traffic → segment_traffic_15m (son 2 bin, upsert)
  generate_segment_forecasts  :03 :18 :33 :48  son 7 günlük panel → tüm segmentler × ufuklar → Redis
  evaluate_segment_forecasts  her saat :52     önceki saatin tahminleri ↔ gerçekleşen → segment_forecast_metrics
                                               (saat × ufuk tek toplu satır; 90 günden eskisi silinir)
  export_daily_segment_bins   her gece 00:40   son 20 günün depoda olmayan saatleri (15m) → bin deposu
  refresh_segment_profile     Pazartesi 02:40  haftalık profili son 56 günle yenile (yeniden eğitim yok)
Kuyruktan: segment_forecast_startup (açılıştan 2 dk sonra; modeli yükler, bir tahmin üretir) ve
backup_segment_artifact (etkin sürümün B2'de doğrulanmış yedeği yoksa → models/segment/<sürüm>/).

Redis anahtarları (hepsi TTL'li: Redis volatile-lru yalnız TTL'li anahtarları atar):
  segfc:meta                    son çalıştırmanın özeti (sürüm, issued_at, ufuklar, sunum, backtest)
  segfc:h:{dk}                  ufuk başına compact JSON: segments = [[segment_id, hız, sınıf], ...]
  segfc:seg                     hash: segment_id → [[dk, hız, sınıf], ...] (geçici anahtara yazılıp RENAME)
  segfc:run:{origin_iso}        online değerlendirme için sıkıştırılmış tahmin (26 saat)
  segfc:backup_attempt:{sürüm}  B2 yedeği deneme kısıtı (6 saat)

Model artefaktı yoksa (henüz kopyalanmadıysa) job'lar sessizce atlar, monitor "segment modeli yok"
warning'i verir; toplama job'u yine çalışır ki model geldiğinde geçmiş hazır olsun.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import time
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

STARTUP_JOB = "segment_forecast_startup"
BACKUP_JOB = "backup_segment_artifact"
STARTUP_DELAY = timedelta(minutes=2)
# Son 2 saat her turda DB'den yeniden okunur: geç toplanan bin'ler panele girsin
REFETCH_BINS = 8
# Panelde kalan boşluklar (açılış, toplama gecikmesi, sonradan doldurulan depo) en geç bu sürede kapanır
FULL_RELOAD_AFTER = timedelta(hours=6)
SEG_HASH_CHUNK = 2000
METRICS_RETENTION = timedelta(days=90)
BACKUP_ATTEMPT_TTL = timedelta(hours=6)
BACKUP_MARKER = "b2_backup.json"
BACKUP_ALERT_KEY = "segfc_backup"
# Profil yenilemede segment parçası: 1500'de tepe +635 MB, 500'de +271 MB (Linux arm64, 56 gün); süre 20 → 28 sn
PROFILE_CHUNK_ROWS = 500
BACKUP_ALERT_TITLE = "Segment modeli B2'ye yedeklenemedi"
META_KEY = "segfc:meta"
SEG_KEY = "segfc:seg"
HORIZON_KEY = "segfc:h:{h}"
RUN_KEY = "segfc:run:{origin}"
ATTEMPT_KEY = "segfc:backup_attempt:{version}"

_AGG_SQL = """
    INSERT INTO segment_traffic_15m (bin_start, segment_id, speed_kmh, speed_mean, congestion_class, n_obs)
    SELECT
        to_timestamp(floor(extract(epoch FROM collected_at) / :bin_s) * :bin_s) AS bin_start,
        segment_id,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY speed_kmh)        AS speed_kmh,
        avg(speed_kmh)                                                AS speed_mean,
        percentile_disc(0.5) WITHIN GROUP (ORDER BY congestion_class) AS congestion_class,
        LEAST(count(*), 32767)                                        AS n_obs
    FROM segment_traffic
    WHERE collected_at >= :lo AND collected_at < :hi
      AND speed_kmh BETWEEN 1 AND 180
    GROUP BY 1, 2
    ON CONFLICT (bin_start, segment_id) DO UPDATE SET
        speed_kmh = EXCLUDED.speed_kmh,
        speed_mean = EXCLUDED.speed_mean,
        congestion_class = EXCLUDED.congestion_class,
        n_obs = EXCLUDED.n_obs
"""

_BINS_SQL = """
    SELECT bin_start, segment_id, speed_kmh, congestion_class
    FROM segment_traffic_15m
    WHERE bin_start >= :lo AND bin_start < :hi
"""
# DISTINCT date_trunc('hour', bin_start) ile aynı küme; saat başına bir indeks yoklaması, 20 günü taramaz.
_HOURS_SQL = """
    SELECT h FROM generate_series(
        CAST(:lo AS timestamptz), CAST(:hi AS timestamptz) - interval '1 hour', interval '1 hour'
    ) AS h
    WHERE EXISTS (
        SELECT 1 FROM segment_traffic_15m s WHERE s.bin_start >= h AND s.bin_start < h + interval '1 hour'
    )
"""
_METRICS_UPSERT_SQL = """
    INSERT INTO segment_forecast_metrics
        (target_bin, horizon_min, model_version, served, n, mae_kmh, rmse_kmh, class_acc, macro_f1,
         class_within1, jam_precision, jam_recall, jam_n, jam_mae_kmh, persistence_mae_kmh,
         persistence_jam_mae_kmh)
    VALUES (:t, :h, :v, :served, :n, :mae, :rmse, :acc, :mf1, :w1, :jp, :jr, :jn, :jmae, :pmae, :pjmae)
    ON CONFLICT (target_bin, horizon_min) DO UPDATE SET
        model_version = EXCLUDED.model_version, served = EXCLUDED.served, n = EXCLUDED.n,
        mae_kmh = EXCLUDED.mae_kmh, rmse_kmh = EXCLUDED.rmse_kmh, class_acc = EXCLUDED.class_acc,
        macro_f1 = EXCLUDED.macro_f1, class_within1 = EXCLUDED.class_within1,
        jam_precision = EXCLUDED.jam_precision, jam_recall = EXCLUDED.jam_recall, jam_n = EXCLUDED.jam_n,
        jam_mae_kmh = EXCLUDED.jam_mae_kmh, persistence_mae_kmh = EXCLUDED.persistence_mae_kmh,
        persistence_jam_mae_kmh = EXCLUDED.persistence_jam_mae_kmh, evaluated_at = now()
"""


def _settings():
    from config.settings import get_settings

    return get_settings().segment_forecast


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _floor(ts: datetime, minutes: int) -> datetime:
    epoch = int(ts.timestamp())
    step = minutes * 60
    return datetime.fromtimestamp(epoch - epoch % step, tz=timezone.utc)


def _day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def current_rss_mb() -> float | None:
    """Süreç belleği (Linux /proc; macOS'ta tepe değer)."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 1)
    except OSError:
        pass
    from src.segment_forecast.model import peak_rss_mb

    return peak_rss_mb()


# ── Artefakt ──────────────────────────────────────────────────────────────────

def active_version(artifacts_dir: str | Path) -> str | None:
    """LATEST'in gösterdiği sürüm; dosya ya da sürümün meta.json'u yoksa None."""
    root = Path(artifacts_dir)
    try:
        version = (root / "LATEST").read_text().strip()
    except OSError:
        return None
    return version if version and (root / version / "meta.json").exists() else None


def is_backed_up(artifacts_dir: str | Path, version: str) -> bool:
    return (Path(artifacts_dir) / version / BACKUP_MARKER).exists()


_forecaster = None
_forecaster_key: tuple | None = None
_generate_lock = asyncio.Lock()


def _profile_key(root: Path, version: str) -> tuple:
    prof = root / version / "profile.npz"
    return version, prof.stat().st_mtime if prof.exists() else 0


def _get_forecaster():
    """LATEST veya profile.npz değişince artefaktı yeniden yükle (lazy, önbellekli). Model yoksa None."""
    global _forecaster, _forecaster_key
    from src.segment_forecast.inference import SegmentForecaster

    root = Path(_settings().artifacts_dir)
    version = active_version(root)
    if version is None:
        return None
    key = _profile_key(root, version)
    if _forecaster is None or key != _forecaster_key:
        t0 = time.time()
        _forecaster = SegmentForecaster.load(root, version)
        _forecaster_key = key
        _panel_cache.reset()
        logger.info("Segment tahmin modeli yüklendi: %s (%d segment, %.1fs, sunum %s)",
                    version, len(_forecaster.seg_ids), time.time() - t0, _forecaster.serving or "model")
    return _forecaster


# ── Veri erişimi ──────────────────────────────────────────────────────────────

async def _fetch_bins_db(lo: datetime, hi: datetime, chunk_hours: int = 2) -> pd.DataFrame:
    from sqlalchemy import text

    from src.infrastructure.database.connection import AsyncSessionLocal

    frames = []
    cur = lo
    async with AsyncSessionLocal() as session:
        while cur < hi:
            nxt = min(hi, cur + timedelta(hours=chunk_hours))
            rows = (await session.execute(text(_BINS_SQL), {"lo": cur, "hi": nxt})).all()
            if rows:
                frames.append(pd.DataFrame(rows, columns=["bin_start", "segment_id", "speed_kmh", "congestion_class"]))
            cur = nxt
    if not frames:
        return pd.DataFrame(columns=["bin_start", "segment_id", "speed_kmh", "congestion_class"])
    df = pd.concat(frames, ignore_index=True)
    df["bin_start"] = pd.to_datetime(df["bin_start"], utc=True)
    return df


def missing_hour_spans(present: set[int], lo: datetime, hi: datetime) -> list[tuple[datetime, datetime]]:
    """[lo, hi) içinde (aynı UTC gününde) present'te olmayan saatlerin ardışık aralıkları."""
    spans: list[tuple[datetime, datetime]] = []
    cur = lo.replace(minute=0, second=0, microsecond=0)
    while cur < hi:
        nxt = cur + timedelta(hours=1)
        if cur.hour not in present:
            s_lo, s_hi = max(cur, lo), min(nxt, hi)
            if spans and spans[-1][1] == s_lo:
                spans[-1] = (spans[-1][0], s_hi)
            else:
                spans.append((s_lo, s_hi))
        cur = nxt
    return spans


def _fill_from_store(panel, store, lo: datetime, hi: datetime) -> int:
    from src.segment_forecast.store import fill_panel

    return fill_panel(panel, store.read_range(pd.Timestamp(lo), pd.Timestamp(hi)))


async def _fill_panel_range(panel, lo: datetime, hi: datetime, today: date) -> int:
    """[lo, hi) gün gün: geçmiş günler bin deposundan (depoda olmayan saatler 15m tablosundan), bugün
    15m'den. Bellek tek günün satırlarıyla sınırlı (tam pencere tek çerçevede birleştirilmez)."""
    from src.segment_forecast.store import BinStore, fill_panel

    store = BinStore(_settings().bins_dir)
    rows = 0
    day = lo.date()
    while day <= (hi - timedelta(microseconds=1)).date():
        d_lo, d_hi = max(lo, _day_start(day)), min(hi, _day_start(day) + timedelta(days=1))
        spans = [(d_lo, d_hi)]
        if day < today and store.has_day(day):
            rows += await asyncio.to_thread(_fill_from_store, panel, store, d_lo, d_hi)
            spans = missing_hour_spans(await asyncio.to_thread(store.day_hours, day), d_lo, d_hi)
        for s_lo, s_hi in spans:
            rows += fill_panel(panel, await _fetch_bins_db(s_lo, s_hi))
        day += timedelta(days=1)
    return rows


class _LivePanelCache:
    """Son ~7 günlük paneli bellekte tut; her turda kaydır ve son REFETCH_BINS bin'i DB'den yenile."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.panel = None
        self.loaded_at: datetime | None = None

    async def get(self, seg_ids: np.ndarray, bin_minutes: int, window_bins: int, origin_end: datetime,
                  now: datetime):
        from src.segment_forecast.store import Panel, empty_panel, fill_panel

        delta = timedelta(minutes=bin_minutes)
        start = origin_end - window_bins * delta
        p = self.panel
        cur_end = None if p is None else (p.t0 + p.T * p.bin_delta).to_pydatetime()
        full = (
            p is None or not np.array_equal(p.seg_ids, seg_ids) or p.bin_minutes != bin_minutes
            or p.T != window_bins or origin_end < cur_end or origin_end - cur_end > FULL_RELOAD_AFTER
            or self.loaded_at is None or now - self.loaded_at >= FULL_RELOAD_AFTER
        )
        if full:
            t0 = time.time()
            panel = empty_panel(seg_ids, start, origin_end, bin_minutes)
            rows = await _fill_panel_range(panel, start, origin_end, now.date())
            self.panel, self.loaded_at = panel, now
            logger.info("Panel tam yüklendi: %d satır, kapsama %.1f%%, %.1fs",
                        rows, 100 * panel.coverage(), time.time() - t0)
            return panel, "full"
        shift = int((origin_end - cur_end) / delta)
        if shift:
            p = Panel(
                p.seg_ids, pd.Timestamp(start), bin_minutes,
                np.concatenate([p.speed[:, shift:], np.full((p.S, shift), np.nan, np.float32)], axis=1),
                np.concatenate([p.cc[:, shift:], np.zeros((p.S, shift), np.int8)], axis=1),
            )
        n = min(REFETCH_BINS, p.T)
        p.speed[:, -n:] = np.nan
        p.cc[:, -n:] = 0
        fill_panel(p, await _fetch_bins_db(origin_end - n * delta, origin_end))
        self.panel = p
        return p, "incremental"


_panel_cache = _LivePanelCache()


async def _weather_for(panel, max_k: int):
    """Artefakt hava kullanıyorsa weather_data'dan (lokasyon 1) saatlik yağış/kar."""
    from sqlalchemy import text

    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.segment_forecast.weather import weather_arrays

    times = panel.times(extra=max_k)
    async with AsyncSessionLocal() as session:
        rows = (await session.execute(text("""
            SELECT DISTINCT ON (time) time, precipitation, snowfall
            FROM weather_data
            WHERE location_id = 1 AND time >= :lo AND time <= :hi
            ORDER BY time, is_forecast ASC, fetched_at DESC
        """), {"lo": times[0].to_pydatetime() - timedelta(hours=1), "hi": times[-1].to_pydatetime()})).all()
    if not rows:
        return None
    df = pd.DataFrame(rows, columns=["time", "rain_mm", "snowfall_cm"])
    return weather_arrays(df, times)


# ── Job: 15 dk toplama ────────────────────────────────────────────────────────

async def _aggregate_window(lo: datetime, hi: datetime) -> int:
    from sqlalchemy import text

    from src.infrastructure.database.connection import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        res = await session.execute(text(_AGG_SQL), {"bin_s": _settings().bin_minutes * 60, "lo": lo, "hi": hi})
        await session.commit()
    return res.rowcount or 0


async def aggregate_segment_bins(ctx: dict, lookback_bins: int = 2) -> int | bool:
    """Son tamamlanmış `lookback_bins` bin'i segment_traffic'ten özetle (idempotent upsert)."""
    bm = _settings().bin_minutes
    hi = _floor(_utcnow(), bm)
    lo = hi - timedelta(minutes=bm * lookback_bins)
    t0 = time.time()
    try:
        n = await _aggregate_window(lo, hi)
    except Exception:
        logger.exception("aggregate_segment_bins başarısız (%s → %s)", lo, hi)
        return False
    logger.info("aggregate_segment_bins: %s → %s, %d satır (%.1fs)", lo.isoformat(), hi.isoformat(), n, time.time() - t0)
    return n


async def aggregate_segment_bins_catchup(max_hours: int = 24) -> int:
    """Son mevcut bin'den (en çok max_hours geriye; ham veri ~24 saat tutuluyor) bugüne kadar
    olan bin'leri saat saat özetler. Kısa bir kesintide yalnız boşluk, ilk kurulumda son gün
    işlenir. Hata yukarı fırlar (çağıran loglar)."""
    from sqlalchemy import text

    from src.infrastructure.database.connection import AsyncSessionLocal

    bm = _settings().bin_minutes
    hi = _floor(_utcnow(), bm)
    floor_lo = hi - timedelta(hours=max_hours)
    async with AsyncSessionLocal() as session:
        last = await session.scalar(
            text("SELECT max(bin_start) FROM segment_traffic_15m WHERE bin_start >= :lo"), {"lo": floor_lo}
        )
    # son bin, worker durduğunda yarım kalmış olabilir → onu da yeniden özetle
    lo = max(floor_lo, last - timedelta(minutes=bm)) if last else floor_lo
    total = 0
    cur = lo
    while cur < hi:
        nxt = min(hi, cur + timedelta(hours=1))
        total += await _aggregate_window(cur, nxt)
        cur = nxt
    logger.info("aggregate_segment_bins_catchup: %s → %s, %d satır", lo.isoformat(), hi.isoformat(), total)
    return total


# ── Job: tahmin üret ──────────────────────────────────────────────────────────

def _encode_run(res) -> str:
    buf = io.BytesIO()
    np.savez(
        buf,
        seg_ids=res.seg_ids.astype(np.int32),
        horizons=np.array(res.horizons_min, np.int32),
        speed=np.stack([res.speed_kmh[h] for h in res.horizons_min]).astype(np.float16),
        cls=np.stack([res.congestion_class[h] for h in res.horizons_min]).astype(np.int8),
        version=np.array(res.version),
        served=np.array([res.served.get(h, "model") for h in res.horizons_min]),
        classes=np.array(res.classes, np.int8),
    )
    return base64.b64encode(zlib.compress(buf.getvalue(), 6)).decode("ascii")


def _decode_run(blob: str) -> dict:
    z = np.load(io.BytesIO(zlib.decompress(base64.b64decode(blob))))
    return {k: z[k] for k in z.files}


def backtest_summary(meta: dict, horizons: list[int]) -> dict[str, dict]:
    """Artefakt meta'sından ufuk başına backtest MAE / sınıf metrikleri ve sunulan tahminci."""
    from src.segment_forecast.evaluate import PREDICTORS

    metrics = meta.get("metrics") or {}
    serving = meta.get("serving") or {}
    out = {}
    for h in map(str, horizons):
        m = metrics.get(h) or {}
        out[h] = {
            "served": (serving.get(h) or {}).get("kind") or "model",
            "mae_kmh": {n: (m.get(n) or {}).get("mae_kmh") for n in PREDICTORS},
            "class_acc": {n: (m.get(n) or {}).get("class_acc") for n in PREDICTORS},
            "macro_f1": {n: (m.get(n) or {}).get("macro_f1") for n in PREDICTORS},
            "skill_vs_best_baseline": (m.get("model") or {}).get("skill_vs_best_baseline"),
        }
    return out


async def _publish(res, fc, s, recent_cov: float, extra: dict) -> None:
    from src.infrastructure.cache.redis_manager import get_redis

    bm = res.bin_minutes
    issued = res.issued_at.isoformat()
    seg_list = res.seg_ids.tolist()
    per_seg: dict[int, list] = {sid: [] for sid in seg_list}
    redis = await get_redis()
    pipe = redis.pipeline(transaction=False)
    for h in res.horizons_min:
        sp = np.round(res.speed_kmh[h].astype(float), 1).tolist()
        cl = res.congestion_class[h].astype(int).tolist()
        tgt = res.target_bin_start(h)
        payload = {
            "version": res.version,
            "issued_at": issued,
            "horizon_min": h,
            "served": res.served.get(h, "model"),
            "target_start": tgt.isoformat(),
            "target_end": (tgt + pd.Timedelta(minutes=bm)).isoformat(),
            "segments": [[sid, v, c] for sid, v, c in zip(seg_list, sp, cl, strict=True)],
        }
        pipe.setex(HORIZON_KEY.format(h=h), s.latest_ttl_seconds, json.dumps(payload, separators=(",", ":")))
        for sid, v, c in zip(seg_list, sp, cl, strict=True):
            per_seg[sid].append([h, v, c])
    # Okuyucu hiçbir an boş hash görmesin: geçici anahtar doldurulur, TTL'i verilir, sonra RENAME (TTL'i taşır)
    tmp = SEG_KEY + ":tmp"
    items = [(str(sid), json.dumps(vals, separators=(",", ":"))) for sid, vals in per_seg.items()]
    pipe.delete(tmp)
    for i in range(0, len(items), SEG_HASH_CHUNK):
        pipe.hset(tmp, mapping=dict(items[i:i + SEG_HASH_CHUNK]))
        if i == 0:
            pipe.expire(tmp, s.latest_ttl_seconds)
    if items:
        pipe.rename(tmp, SEG_KEY)
    pipe.setex(RUN_KEY.format(origin=res.origin_bin_start.isoformat()), s.run_ttl_seconds, _encode_run(res))
    meta = {
        "version": res.version,
        "issued_at": issued,
        "origin_bin_start": res.origin_bin_start.isoformat(),
        "bin_minutes": bm,
        "horizons_min": res.horizons_min,
        "n_segments": len(seg_list),
        "classes": list(res.classes),
        "recent_coverage": round(recent_cov, 4),
        "serving": fc.meta.get("serving") or {},
        "served": {str(h): res.served.get(h, "model") for h in res.horizons_min},
        "backtest": backtest_summary(fc.meta, res.horizons_min),
        "data_start": fc.meta.get("data_start"),
        "trained_until": fc.meta.get("data_end"),
        "test_start": fc.meta.get("test_start"),
        **extra,
    }
    pipe.setex(META_KEY, s.latest_ttl_seconds, json.dumps(meta))
    await pipe.execute()


async def generate_segment_forecasts(ctx: dict) -> dict | None:
    s = _settings()
    if not s.enabled:
        return None
    if _generate_lock.locked():
        logger.warning("generate_segment_forecasts: önceki tur sürüyor — atlandı")
        return None
    async with _generate_lock:
        fc = await asyncio.to_thread(_get_forecaster)
        if fc is None:
            logger.info("generate_segment_forecasts: model artefaktı yok (%s/LATEST) — atlandı", s.artifacts_dir)
            return None
        t0 = time.time()
        now = _utcnow()
        bm = fc.bin_minutes
        origin_end = _floor(now, bm)
        window = max(fc.history_bins_needed(), s.history_days * 1440 // bm + 60 // bm)
        panel, mode = await _panel_cache.get(fc.seg_ids, bm, window, origin_end, now)
        t_panel = time.time() - t0
        recent_cov = float(np.isfinite(panel.speed[:, -1]).mean())
        if recent_cov < 0.2:
            logger.warning("generate_segment_forecasts: son bin kapsaması %%%.1f — toplayıcı/aggregate gecikmiş olabilir",
                           100 * recent_cov)
        weather = await _weather_for(panel, max(fc.horizons) // bm) if fc.use_weather else None
        res = await asyncio.to_thread(fc.predict, panel, weather)
        t_pred = time.time() - t0 - t_panel
        timings = {"panel_mode": mode, "panel_seconds": round(t_panel, 2), "predict_seconds": round(t_pred, 2)}
        await _publish(res, fc, s, recent_cov, timings)
        total = time.time() - t0
        rss = current_rss_mb()
        logger.info("generate_segment_forecasts: %d segment × %d ufuk, origin=%s, panel %s %.1fs, tahmin %.1fs, "
                    "toplam %.1fs, RSS %s MB", len(res.seg_ids), len(res.horizons_min), res.origin_bin_start,
                    mode, t_panel, t_pred, total, rss)
    await _maybe_enqueue_backup(ctx, fc.version)
    return {"issued_at": res.issued_at.isoformat(), "n_segments": len(res.seg_ids), "seconds": round(total, 1),
            "rss_mb": rss, **timings}


async def segment_forecast_startup(ctx: dict) -> dict | None:
    """Açılıştan STARTUP_DELAY sonra (lokasyon catch-up'ı 15m'yi doldurmuş olsun): modeli yükler ve bir
    tahmin üretir; Redis'teki tahminler restart'tan sonra ilk cron'u beklemez."""
    return await generate_segment_forecasts(ctx)


async def enqueue_segment_forecast_startup(ctx: dict) -> None:
    redis = ctx.get("redis")
    if redis is None:
        return
    try:
        await redis.enqueue_job(STARTUP_JOB, _defer_by=STARTUP_DELAY)
    except Exception:
        logger.exception("segment_forecast_startup kuyruğa atılamadı")


# ── Artefakt B2 yedeği ───────────────────────────────────────────────────────

async def _maybe_enqueue_backup(ctx: dict, version: str) -> None:
    """Etkin sürümün doğrulanmış B2 yedeği yoksa yedek job'unu kuyruğa at (6 saatte en çok bir kez)."""
    from config.settings import get_settings
    from src.infrastructure.cache.redis_manager import get_redis

    settings = get_settings()
    if not settings.archive.enabled or is_backed_up(settings.segment_forecast.artifacts_dir, version):
        return
    queue = ctx.get("redis")
    if queue is None:
        return
    try:
        redis = await get_redis()
        if not await redis.set(ATTEMPT_KEY.format(version=version), _utcnow().isoformat(), nx=True,
                               ex=int(BACKUP_ATTEMPT_TTL.total_seconds())):
            return
        await queue.enqueue_job(BACKUP_JOB, version)
    except Exception:
        logger.exception("backup_segment_artifact kuyruğa atılamadı (%s)", version)


def _backup_marker(d: Path, remote_dir: str, now: datetime) -> dict:
    from src.scripts.archive.checksum import sha1_file
    from src.segment_forecast.model import MANIFEST

    manifest = json.loads((d / MANIFEST).read_text(encoding="utf-8"))
    files = {name: {**entry, "sha1": sha1_file(d / name)} for name, entry in manifest["files"].items()}
    files[MANIFEST] = {"size": (d / MANIFEST).stat().st_size, "sha1": sha1_file(d / MANIFEST)}
    return {"version": d.name, "remote_dir": remote_dir, "verified_at": now.isoformat(), "files": files}


async def backup_segment_artifact(ctx: dict, version: str | None = None, backup: Any = None) -> dict | None:
    """Sürüm klasörünü (manifest'teki dosyalar + manifest) B2'ye models/segment/<sürüm>/ olarak yükler.
    Önce yerel manifest (boyut + sha256), sonra listelemeden boyut + B2 SHA-1 doğrulanır; tutarsa
    b2_backup.json işareti yazılır, bir daha yüklenmez. Hata → warning (6 saat sonra yeniden denenir)."""
    from config.settings import get_settings
    from src.infrastructure.cache.redis_manager import get_redis
    from src.infrastructure.notify import Level
    from src.segment_forecast.model import MANIFEST, manifest_files, verify_manifest
    from src.services.model_store import backup_version
    from src.services.monitor_worker import build_alert_manager

    settings = get_settings()
    root = Path(settings.segment_forecast.artifacts_dir)
    version = version or active_version(root)
    if version is None:
        return None
    d = root / version
    if is_backed_up(root, version):
        return {"version": version, "status": "zaten yedekli"}
    if not settings.archive.enabled:
        logger.info("backup_segment_artifact: ARCHIVE_ENABLED=false — atlandı")
        return None
    alerts = build_alert_manager(await get_redis(), settings)
    remote_dir = f"{settings.archive.b2_remote.rstrip('/')}/models/segment/{version}"
    problems = await asyncio.to_thread(verify_manifest, d)
    if problems:
        detail = f"{d}: manifest tutmuyor, yüklenmedi: {'; '.join(problems)[:300]}"
    else:
        files = [d / MANIFEST, *manifest_files(d)]
        try:
            bad = await (backup or backup_version)(files, remote_dir, settings.archive, staging_root=root)
        except Exception as exc:
            bad, detail = None, f"{remote_dir}: {type(exc).__name__}: {str(exc)[:300]}"
        else:
            detail = f"{remote_dir}: boyut/SHA-1 tutmayan: {', '.join(bad)}" if bad else ""
        if bad == []:
            marker = await asyncio.to_thread(_backup_marker, d, remote_dir, _utcnow())
            (d / BACKUP_MARKER).write_text(json.dumps(marker, indent=2), encoding="utf-8")
            await alerts.resolve(BACKUP_ALERT_KEY)
            logger.info("backup_segment_artifact: %s → %s doğrulandı (%d dosya)", version, remote_dir, len(files))
            return {"version": version, "status": "yedeklendi", "remote_dir": remote_dir}
    logger.error("backup_segment_artifact: %s", detail)
    await alerts.fire(BACKUP_ALERT_KEY, Level.WARNING, BACKUP_ALERT_TITLE,
                      detail + f". {int(BACKUP_ATTEMPT_TTL.total_seconds() // 3600)} saat sonra yeniden denenir "
                      "(docs/ops.md \"Segment tahmini\").")
    return {"version": version, "status": "hata", "detail": detail}


# ── Job: online değerlendirme ────────────────────────────────────────────────

def metrics_row(j: pd.DataFrame, pj: pd.DataFrame, classes: tuple[int, ...] | None = None) -> dict:
    """Saatin (hedef bin'ler birleşik) toplu doğruluğu. j: speed, cls, speed_kmh, congestion_class;
    pj: persistence (p = origin bin'inin gerçek hızı) + speed_kmh, congestion_class. classes: artefaktın
    üretebildiği sınıflar (makro-F1 bunlar üzerinden; verilmezse 1–4). jam_*: gerçek sınıf ≥ JAM_MIN_CLASS
    (2026-12-21'den beri 4; önceki satırlar ≥ 3, docs/ops.md)."""
    from src.segment_forecast.evaluate import CLASSES, JAM_MIN_CLASS, class_metrics, regression_metrics

    true_cls = j["congestion_class"].fillna(0).to_numpy(int)
    pred, true = j["speed"].to_numpy(np.float32), j["speed_kmh"].to_numpy(np.float32)
    m = regression_metrics(pred, true)
    c = class_metrics(j["cls"].to_numpy(int), true_cls, classes or CLASSES)
    jam = true_cls >= JAM_MIN_CLASS
    mj = regression_metrics(pred[jam], true[jam])
    pm, pmj = {}, {}
    if len(pj):
        p, pt = pj["p"].to_numpy(np.float32), pj["speed_kmh"].to_numpy(np.float32)
        pjam = pj["congestion_class"].fillna(0).to_numpy(int) >= JAM_MIN_CLASS
        pm, pmj = regression_metrics(p, pt), regression_metrics(p[pjam], pt[pjam])
    return {
        "n": m.get("n", 0), "mae": m.get("mae_kmh"), "rmse": m.get("rmse_kmh"),
        "acc": c.get("class_acc"), "mf1": c.get("macro_f1"), "w1": c.get("class_within1"),
        "jp": c.get("jam_precision"), "jr": c.get("jam_recall"),
        "jn": mj.get("n", 0), "jmae": mj.get("mae_kmh"),
        "pmae": pm.get("mae_kmh"), "pjmae": pmj.get("mae_kmh"),
    }


async def evaluate_segment_forecasts(ctx: dict) -> int:
    """Önceki tam saatin hedef bin'lerini her ufkun tahminiyle karşılaştırır; ufuk başına saatlik tek satır
    (target_bin = saat başı). Segment başına satır yazılmaz. 90 günden eski satırlar silinir."""
    from sqlalchemy import text

    from src.infrastructure.cache.redis_manager import get_redis
    from src.infrastructure.database.connection import AsyncSessionLocal

    s = _settings()
    bm = s.bin_minutes
    hour = _utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    targets = [hour + timedelta(minutes=bm * i) for i in range(60 // bm)]
    redis = await get_redis()
    runs: dict[datetime, dict | None] = {}
    bins: dict[datetime, pd.DataFrame] = {}
    written = 0

    async def run_at(origin: datetime) -> dict | None:
        if origin not in runs:
            blob = await redis.get(RUN_KEY.format(origin=origin.isoformat()))
            runs[origin] = _decode_run(blob) if blob else None
        return runs[origin]

    async def bins_at(session, ts: datetime) -> pd.DataFrame:
        if ts not in bins:
            rows = (await session.execute(text(
                "SELECT segment_id, speed_kmh, congestion_class FROM segment_traffic_15m WHERE bin_start = :t"
            ), {"t": ts})).all()
            bins[ts] = pd.DataFrame(rows, columns=["segment_id", "speed_kmh", "congestion_class"]).set_index("segment_id")
        return bins[ts]

    async with AsyncSessionLocal() as session:
        for h in s.horizons:
            parts, pers, version, served, classes = [], [], None, None, None
            for tgt in targets:
                origin = tgt - timedelta(minutes=h)
                run = await run_at(origin)
                if run is None:
                    continue
                idx = np.where(run["horizons"] == h)[0]
                actual = await bins_at(session, tgt)
                if not len(idx) or actual.empty:
                    continue
                pred = pd.DataFrame({
                    "speed": run["speed"][idx[0]].astype(np.float32),
                    "cls": run["cls"][idx[0]],
                }, index=run["seg_ids"].astype(int))
                parts.append(pred.join(actual, how="inner"))
                version = str(run["version"]) if "version" in run else version
                served = str(run["served"][idx[0]]) if "served" in run else served
                classes = tuple(int(c) for c in run["classes"]) if "classes" in run else classes
                orig = await bins_at(session, origin)
                pers.append(orig[["speed_kmh"]].rename(columns={"speed_kmh": "p"}).join(actual, how="inner"))
            j = pd.concat(parts) if parts else pd.DataFrame()
            if j.empty:
                continue
            row = metrics_row(j, pd.concat(pers) if pers else pd.DataFrame(), classes)
            await session.execute(text(_METRICS_UPSERT_SQL), {"t": hour, "h": h, "v": version, "served": served, **row})
            written += 1
        await session.execute(text("DELETE FROM segment_forecast_metrics WHERE target_bin < :cut"),
                              {"cut": hour - METRICS_RETENTION})
        await session.commit()
    logger.info("evaluate_segment_forecasts: %s saati, %d ufuk değerlendirildi", hour.isoformat(), written)
    return written


# ── Job: günlük parquet export ───────────────────────────────────────────────

async def _db_bin_hours(lo: datetime, hi: datetime) -> set[datetime]:
    """[lo, hi) içinde segment_traffic_15m'de en az bir bin'i olan saatler."""
    from sqlalchemy import text

    from src.infrastructure.database.connection import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        rows = (await session.execute(text(_HOURS_SQL), {"lo": lo, "hi": hi})).all()
    return {r[0].astimezone(timezone.utc) for r in rows}


async def export_daily_segment_bins(ctx: dict, max_days_back: int = 20) -> list[str]:
    """Son günleri (bugün hariç) segment_traffic_15m'den bin deposuna yazar ya da onarır: gün depoda
    yoksa ya da 15m'de depoda hiç bin'i olmayan saatler varsa, o saatler merge_day ile eklenir
    (mevcut satırlar kalır). Böylece kısmi kaynakla kısalmış bir gün 15m retention'ı (21 gün)
    içinde kendiliğinden tamamlanır."""
    import pyarrow as pa

    from src.segment_forecast.store import BinStore, hour_ranges

    store = BinStore(_settings().bins_dir)
    today = _utcnow().date()
    first = today - timedelta(days=max_days_back)
    window_lo = _day_start(first)
    window_hi = _day_start(today)
    db_hours: dict[date, set[int]] = {}
    for h in await _db_bin_hours(window_lo, window_hi):
        db_hours.setdefault(h.date(), set()).add(h.hour)

    written = []
    for back in range(max_days_back, 0, -1):
        day: date = today - timedelta(days=back)
        need = sorted(db_hours.get(day, set()) - await asyncio.to_thread(store.day_hours, day))
        if not need:
            continue
        lo = _day_start(day)
        df = await _fetch_bins_db(lo + timedelta(hours=need[0]), lo + timedelta(hours=need[-1] + 1))
        if not df.empty:
            df = df[df["bin_start"].dt.hour.isin(need)]
        if df.empty:
            continue
        df = df.assign(
            speed_kmh=df["speed_kmh"].astype("float32"),
            congestion_class=pd.to_numeric(df["congestion_class"], errors="coerce").astype("Int8"),
        )
        added = await asyncio.to_thread(store.merge_day, day, pa.Table.from_pandas(df, preserve_index=False))
        written.append(day.isoformat())
        logger.info("export_daily_segment_bins: %s ← 15m, %d saat (%s), %d satır eklendi",
                    day, len(need), hour_ranges(need), added)
    return written


# ── Job: haftalık profil yenileme ────────────────────────────────────────────

async def refresh_segment_profile(ctx: dict) -> dict | None:
    global _forecaster_key
    from src.segment_forecast.store import BinStore

    s = _settings()
    fc = await asyncio.to_thread(_get_forecaster)
    if fc is None:
        return None
    await export_daily_segment_bins(ctx)
    store = BinStore(s.bins_dir)
    end = pd.Timestamp(_utcnow().date(), tz="UTC")
    try:
        info = await asyncio.to_thread(fc.refresh_profile, store, end, s.profile_window_days, PROFILE_CHUNK_ROWS)
    except ValueError as e:
        logger.warning("refresh_segment_profile atlandı: %s", e)
        return None
    path = await asyncio.to_thread(fc.save_profile, s.artifacts_dir)
    # Bellekteki model yeni profili zaten taşıyor; mtime değişti diye artefakt yeniden yüklenmesin
    if _forecaster is fc:
        _forecaster_key = _profile_key(Path(s.artifacts_dir), fc.version)
    logger.info("refresh_segment_profile: %s → %s", info, path)
    return info
