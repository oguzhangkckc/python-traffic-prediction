"""
Tüm segmentler için canlı trafik tahmini — ARQ job'ları.

Job'lar (zamanlamalar job_manager.py'de):
  aggregate_segment_bins      :01 :16 :31 :46  segment_traffic → segment_traffic_15m (son 2 bin, upsert)  [bağlı]
  export_daily_segment_bins   her gece 00:40   son 20 günün depoda olmayan saatleri (15m) → bin deposu    [bağlı]
  generate_segment_forecasts  :03 :18 :33 :48  son 7 günlük panel → tüm segmentler × ufuklar → Redis
  evaluate_segment_forecasts  her saat :52     önceki saatin tahminlerini gerçekleşenle karşılaştır → DB
  refresh_segment_profile     Pazartesi 02:40  haftalık profili son 56 günle yenile (yeniden eğitim yok)

Redis anahtarları:
  segfc:meta              son çalıştırmanın özeti (sürüm, issued_at, ufuklar, backtest metrikleri)
  segfc:h:{dk}            ufuk başına compact JSON: segments = [[segment_id, hız, sınıf], ...]
  segfc:seg               hash: segment_id → [[dk, hız, sınıf], ...]
  segfc:run:{origin_iso}  online değerlendirme için sıkıştırılmış tahmin (26 saat)

Model artefaktı yoksa (henüz eğitilmediyse) job'lar sessizce atlar; toplama job'u yine çalışır
ki model geldiğinde geçmiş hazır olsun.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import time
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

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


def _settings():
    from config.settings import get_settings

    return get_settings().segment_forecast


def _floor(ts: datetime, minutes: int) -> datetime:
    epoch = int(ts.timestamp())
    step = minutes * 60
    return datetime.fromtimestamp(epoch - epoch % step, tz=timezone.utc)


# ── Model önbelleği ───────────────────────────────────────────────────────────

_forecaster = None
_forecaster_key: tuple | None = None


def _get_forecaster():
    """LATEST veya profile.npz değişince artefaktı yeniden yükle. Model yoksa None."""
    global _forecaster, _forecaster_key
    from src.segment_forecast.inference import SegmentForecaster

    root = Path(_settings().artifacts_dir)
    latest = root / "LATEST"
    if not latest.exists():
        return None
    version = latest.read_text().strip()
    prof = root / version / "profile.npz"
    key = (version, prof.stat().st_mtime if prof.exists() else 0)
    if _forecaster is None or key != _forecaster_key:
        t0 = time.time()
        _forecaster = SegmentForecaster.load(root, version)
        _forecaster_key = key
        _panel_cache.reset()
        logger.info("Segment tahmin modeli yüklendi: %s (%d segment, %.1fs)",
                    version, len(_forecaster.seg_ids), time.time() - t0)
    return _forecaster


# ── Veri erişimi ──────────────────────────────────────────────────────────────

async def _fetch_bins_db(lo: datetime, hi: datetime, chunk_hours: int = 6) -> pd.DataFrame:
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


async def _load_bins(lo: datetime, hi: datetime) -> pd.DataFrame:
    """Geçmiş tam günleri parquet deposundan, eksikleri / bugünü DB'den oku."""
    from src.segment_forecast.store import BinStore

    store = BinStore(_settings().bins_dir)
    today = datetime.now(timezone.utc).date()
    frames = []
    day = lo.date()
    while day <= (hi - timedelta(microseconds=1)).date():
        d_lo = max(lo, datetime(day.year, day.month, day.day, tzinfo=timezone.utc))
        d_hi = min(hi, datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(days=1))
        if day < today and store.has_day(day):
            frames.append(store.read_range(pd.Timestamp(d_lo), pd.Timestamp(d_hi)))
        else:
            frames.append(await _fetch_bins_db(d_lo, d_hi))
        day += timedelta(days=1)
    frames = [f for f in frames if len(f)]
    if not frames:
        return pd.DataFrame(columns=["bin_start", "segment_id", "speed_kmh", "congestion_class"])
    return pd.concat(frames, ignore_index=True)


class _LivePanelCache:
    """Son ~7 günlük paneli bellekte tut; her çalıştırmada yalnızca yeni bin'leri çek."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.panel = None

    async def get(self, seg_ids: np.ndarray, bin_minutes: int, window_bins: int, origin_end: datetime):
        from src.segment_forecast.store import Panel, panel_from_frame

        delta = timedelta(minutes=bin_minutes)
        start = origin_end - window_bins * delta
        p = self.panel
        cur_end = None if p is None else (p.t0 + p.T * p.bin_delta).to_pydatetime()
        full = (
            p is None or not np.array_equal(p.seg_ids, seg_ids) or p.bin_minutes != bin_minutes
            or cur_end is None or origin_end < cur_end or origin_end - cur_end > timedelta(hours=6)
        )
        if full:
            t0 = time.time()
            df = await _load_bins(start, origin_end)
            self.panel = panel_from_frame(df, pd.Timestamp(start), pd.Timestamp(origin_end), bin_minutes, seg_ids)
            logger.info("Panel tam yüklendi: %d satır, kapsama %.1f%%, %.1fs",
                        len(df), 100 * self.panel.coverage(), time.time() - t0)
            return self.panel
        # kaydır + son 2 bin'i (geç gelen veri için) yeniden çek
        shift = int((origin_end - cur_end) / delta)
        speed = np.concatenate([p.speed, np.full((p.S, shift), np.nan, np.float32)], axis=1)[:, -window_bins:]
        cc = np.concatenate([p.cc, np.zeros((p.S, shift), np.int8)], axis=1)[:, -window_bins:]
        if speed.shape[1] < window_bins:  # pencere büyüdüyse
            pad = window_bins - speed.shape[1]
            speed = np.concatenate([np.full((p.S, pad), np.nan, np.float32), speed], axis=1)
            cc = np.concatenate([np.zeros((p.S, pad), np.int8), cc], axis=1)
        refetch_lo = cur_end - 2 * delta
        df = await _fetch_bins_db(refetch_lo, origin_end)
        fresh = panel_from_frame(df, pd.Timestamp(refetch_lo), pd.Timestamp(origin_end), bin_minutes, seg_ids)
        n = fresh.T
        speed[:, -n:] = fresh.speed
        cc[:, -n:] = fresh.cc
        self.panel = Panel(seg_ids, pd.Timestamp(start), bin_minutes, speed, cc)
        return self.panel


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
    hi = _floor(datetime.now(timezone.utc), bm)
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
    hi = _floor(datetime.now(timezone.utc), bm)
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
    )
    return base64.b64encode(zlib.compress(buf.getvalue(), 6)).decode("ascii")


def _decode_run(blob: str) -> dict:
    z = np.load(io.BytesIO(zlib.decompress(base64.b64decode(blob))))
    return {k: z[k] for k in z.files}


async def generate_segment_forecasts(ctx: dict) -> dict | None:
    from src.infrastructure.cache.redis_manager import get_redis

    s = _settings()
    if not s.enabled:
        return None
    fc = _get_forecaster()
    if fc is None:
        logger.info("generate_segment_forecasts: model artefaktı yok (%s/LATEST) — atlandı", s.artifacts_dir)
        return None
    t0 = time.time()
    bm = fc.bin_minutes
    origin_end = _floor(datetime.now(timezone.utc), bm)
    window = max(fc.history_bins_needed(), s.history_days * 1440 // bm + 60 // bm)
    panel = await _panel_cache.get(fc.seg_ids, bm, window, origin_end)
    recent_cov = float(np.isfinite(panel.speed[:, -1]).mean())
    if recent_cov < 0.2:
        logger.warning("generate_segment_forecasts: son bin kapsaması %%%.1f — toplayıcı/aggregate gecikmiş olabilir",
                       100 * recent_cov)
    weather = await _weather_for(panel, max(fc.horizons) // bm) if fc.use_weather else None
    res = fc.predict(panel, weather)
    t_pred = time.time() - t0

    issued = res.issued_at.isoformat()
    redis = await get_redis()
    pipe = redis.pipeline(transaction=False)
    seg_list = res.seg_ids.tolist()
    per_seg: dict[int, list] = {sid: [] for sid in seg_list}
    for h in res.horizons_min:
        sp = np.round(res.speed_kmh[h].astype(float), 1).tolist()
        cl = res.congestion_class[h].astype(int).tolist()
        tgt = res.target_bin_start(h)
        payload = {
            "version": res.version,
            "issued_at": issued,
            "horizon_min": h,
            "target_start": tgt.isoformat(),
            "target_end": (tgt + pd.Timedelta(minutes=bm)).isoformat(),
            "segments": [[sid, v, c] for sid, v, c in zip(seg_list, sp, cl, strict=True)],
        }
        pipe.setex(f"segfc:h:{h}", s.latest_ttl_seconds, json.dumps(payload, separators=(",", ":")))
        for sid, v, c in zip(seg_list, sp, cl, strict=True):
            per_seg[sid].append([h, v, c])
    pipe.delete("segfc:seg")
    mapping = {str(sid): json.dumps(vals, separators=(",", ":")) for sid, vals in per_seg.items()}
    pipe.hset("segfc:seg", mapping=mapping)
    pipe.expire("segfc:seg", s.latest_ttl_seconds)
    pipe.setex(f"segfc:run:{res.origin_bin_start.isoformat()}", s.run_ttl_seconds, _encode_run(res))
    backtest = {
        h: {k: (fc.meta.get("metrics", {}).get(h, {}).get("model", {}) or {}).get(k)
            for k in ("mae_kmh", "class_acc", "skill_vs_best_baseline")}
        for h in map(str, res.horizons_min)
    }
    meta = {
        "version": res.version,
        "issued_at": issued,
        "origin_bin_start": res.origin_bin_start.isoformat(),
        "bin_minutes": bm,
        "horizons_min": res.horizons_min,
        "n_segments": len(seg_list),
        "recent_coverage": round(recent_cov, 4),
        "backtest": backtest,
        "trained_until": fc.meta.get("data_end"),
    }
    pipe.setex("segfc:meta", s.latest_ttl_seconds, json.dumps(meta))
    await pipe.execute()
    logger.info("generate_segment_forecasts: %d segment × %d ufuk, origin=%s, tahmin %.1fs, toplam %.1fs",
                len(seg_list), len(res.horizons_min), res.origin_bin_start, t_pred, time.time() - t0)
    return {"issued_at": issued, "n_segments": len(seg_list)}


# ── Job: online değerlendirme ────────────────────────────────────────────────

async def evaluate_segment_forecasts(ctx: dict) -> int:
    """Önceki tam saatin 4 hedef bin'i için her ufkun tahminini gerçekleşenle karşılaştır."""
    from sqlalchemy import text

    from src.infrastructure.cache.redis_manager import get_redis
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.segment_forecast.evaluate import class_metrics, regression_metrics

    s = _settings()
    bm = s.bin_minutes
    now = datetime.now(timezone.utc)
    hour_end = now.replace(minute=0, second=0, microsecond=0)
    targets = [hour_end - timedelta(hours=1) + timedelta(minutes=bm * i) for i in range(60 // bm)]
    redis = await get_redis()
    written = 0

    async def bins_at(session, ts: datetime) -> pd.DataFrame:
        rows = (await session.execute(text(
            "SELECT segment_id, speed_kmh, congestion_class FROM segment_traffic_15m WHERE bin_start = :t"
        ), {"t": ts})).all()
        return pd.DataFrame(rows, columns=["segment_id", "speed_kmh", "congestion_class"]).set_index("segment_id")

    async with AsyncSessionLocal() as session:
        for tgt in targets:
            actual = await bins_at(session, tgt)
            if actual.empty:
                continue
            for h in s.horizons:
                origin = tgt - timedelta(minutes=h)
                blob = await redis.get(f"segfc:run:{origin.isoformat()}")
                if not blob:
                    continue
                run = _decode_run(blob)
                hi = np.where(run["horizons"] == h)[0]
                if not len(hi):
                    continue
                pred = pd.DataFrame({
                    "speed": run["speed"][hi[0]].astype(np.float32),
                    "cls": run["cls"][hi[0]],
                }, index=run["seg_ids"].astype(int))
                j = pred.join(actual, how="inner")
                if j.empty:
                    continue
                m = regression_metrics(j["speed"].to_numpy(), j["speed_kmh"].to_numpy(np.float32))
                c = class_metrics(j["cls"].to_numpy(), j["congestion_class"].fillna(0).to_numpy(int))
                orig = await bins_at(session, origin)
                pj = orig[["speed_kmh"]].rename(columns={"speed_kmh": "p"}).join(actual, how="inner")
                pm = regression_metrics(pj["p"].to_numpy(np.float32), pj["speed_kmh"].to_numpy(np.float32)) if len(pj) else {}
                await session.execute(text("""
                    INSERT INTO segment_forecast_metrics
                        (target_bin, horizon_min, model_version, n, mae_kmh, rmse_kmh, class_acc,
                         class_within1, jam_precision, jam_recall, persistence_mae_kmh)
                    VALUES (:t, :h, :v, :n, :mae, :rmse, :acc, :w1, :jp, :jr, :pmae)
                    ON CONFLICT (target_bin, horizon_min) DO UPDATE SET
                        model_version = EXCLUDED.model_version, n = EXCLUDED.n, mae_kmh = EXCLUDED.mae_kmh,
                        rmse_kmh = EXCLUDED.rmse_kmh, class_acc = EXCLUDED.class_acc,
                        class_within1 = EXCLUDED.class_within1, jam_precision = EXCLUDED.jam_precision,
                        jam_recall = EXCLUDED.jam_recall, persistence_mae_kmh = EXCLUDED.persistence_mae_kmh,
                        evaluated_at = now()
                """), {
                    "t": tgt, "h": h, "v": _forecaster.version if _forecaster else None, "n": m.get("n", 0),
                    "mae": m.get("mae_kmh"), "rmse": m.get("rmse_kmh"), "acc": c.get("class_acc"),
                    "w1": c.get("class_within1"), "jp": c.get("jam_precision"), "jr": c.get("jam_recall"),
                    "pmae": pm.get("mae_kmh"),
                })
                written += 1
        await session.commit()
    logger.info("evaluate_segment_forecasts: %d (hedef, ufuk) değerlendirildi", written)
    return written


# ── Job: günlük parquet export ───────────────────────────────────────────────

async def _db_bin_hours(lo: datetime, hi: datetime) -> set[datetime]:
    """[lo, hi) içinde segment_traffic_15m'de en az bir bin'i olan saatler."""
    from sqlalchemy import text

    from src.infrastructure.database.connection import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        rows = (await session.execute(text(_HOURS_SQL), {"lo": lo, "hi": hi})).all()
    return {r[0].astimezone(timezone.utc) for r in rows}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def export_daily_segment_bins(ctx: dict, max_days_back: int = 20) -> list[str]:
    """Son günleri (bugün hariç) segment_traffic_15m'den bin deposuna yazar ya da onarır: gün depoda
    yoksa ya da 15m'de depoda hiç bin'i olmayan saatler varsa, o saatler merge_day ile eklenir
    (mevcut satırlar kalır). Böylece kısmi kaynakla kısalmış bir gün 15m retention'ı (21 gün)
    içinde kendiliğinden tamamlanır."""
    import asyncio

    import pyarrow as pa

    from src.segment_forecast.store import BinStore, hour_ranges

    store = BinStore(_settings().bins_dir)
    today = _utcnow().date()
    first = today - timedelta(days=max_days_back)
    window_lo = datetime(first.year, first.month, first.day, tzinfo=timezone.utc)
    window_hi = datetime(today.year, today.month, today.day, tzinfo=timezone.utc)
    db_hours: dict[date, set[int]] = {}
    for h in await _db_bin_hours(window_lo, window_hi):
        db_hours.setdefault(h.date(), set()).add(h.hour)

    written = []
    for back in range(max_days_back, 0, -1):
        day: date = today - timedelta(days=back)
        need = sorted(db_hours.get(day, set()) - await asyncio.to_thread(store.day_hours, day))
        if not need:
            continue
        lo = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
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
    import asyncio

    from src.segment_forecast.store import BinStore

    s = _settings()
    fc = _get_forecaster()
    if fc is None:
        return None
    await export_daily_segment_bins(ctx)
    store = BinStore(s.bins_dir)
    end = pd.Timestamp(datetime.now(timezone.utc).date(), tz="UTC")
    try:
        info = await asyncio.to_thread(fc.refresh_profile, store, end, s.profile_window_days)
    except ValueError as e:
        logger.warning("refresh_segment_profile atlandı: %s", e)
        return None
    path = fc.save_profile(s.artifacts_dir)
    logger.info("refresh_segment_profile: %s → %s", info, path)
    return info


