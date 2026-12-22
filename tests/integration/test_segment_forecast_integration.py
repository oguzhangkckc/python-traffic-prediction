"""Faz 6a (plan 6.7): segment tahmin job'ları gerçek dev DB + Redis ile (pytest -m integration).

Gereken: docker/docker-compose.dev.yml timescaledb (5433) + Redis (REDIS_PORT, örn. 6380), migration 0022.
DB yazmaları tek bir transaction içinde yapılır ve test sonunda geri alınır; Redis'te ayrı bir db (15)
kullanılır ve temizlenir. Model, 40 segmentlik sentetik arşivle (2026-10-05 → 10-30) eğitilir; dev DB'de
o tarihlerde gerçek veri yok.
"""

from __future__ import annotations

import json
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pandas as pd
import pytest
import redis.asyncio as aioredis
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from config.settings import ArchiveSettings, NotifySettings, SegmentForecastSettings, get_settings
from src.infrastructure.database import connection
from src.segment_forecast.store import BinStore
from src.services import segment_forecast_worker as sfw

pytestmark = pytest.mark.integration

UTC = timezone.utc
REDIS_TEST_DB = 15
DAY = date(2026, 10, 30)
BM = 15


def _at(h: int, m: int = 0, day: date = DAY) -> datetime:
    return datetime(day.year, day.month, day.day, h, m, tzinfo=UTC)


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    from src.segment_forecast.ingest import ingest_local
    from src.segment_forecast.model import TrainConfig, train
    from src.segment_forecast.synthetic import generate_archive

    tmp = tmp_path_factory.mktemp("segfc_int")
    generate_archive(tmp / "arch", date(2026, 10, 5), 26, n_segments=40, snapshot_minutes=5, seed=3)
    store = BinStore(tmp / "bins")
    ingest_local(tmp / "arch", store, date(2026, 10, 4), date(2026, 10, 30), BM)
    cfg = TrainConfig(horizons_min=[15, 60], test_days=3, val_days=3, max_train_rows=40_000, learning_rate=0.2,
                      num_leaves=15, max_rounds=60, early_stopping=10, refit=False)
    train(store, tmp / "models", cfg, str(tmp / "arch" / "segment_geometry.json"),
          start=pd.Timestamp("2026-10-04T21:00Z"), end=pd.Timestamp("2026-10-30T21:00Z"), version="t1")
    return tmp


@pytest.fixture
async def redis_client(monkeypatch):
    settings = get_settings().redis
    client = aioredis.from_url(f"redis://{settings.host}:{settings.port}/{REDIS_TEST_DB}", decode_responses=True)
    try:
        await client.ping()
    except Exception as exc:
        await client.aclose()
        pytest.skip(f"Redis {settings.host}:{settings.port} erişilemiyor: {type(exc).__name__}")
    await client.flushdb()

    async def getter():
        return client

    monkeypatch.setattr("src.infrastructure.cache.redis_manager.get_redis", getter)
    yield client
    await client.flushdb()
    await client.aclose()


@pytest.fixture
async def db(monkeypatch):
    engine = create_async_engine(get_settings().db.url)
    try:
        conn = await engine.connect()
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"Dev DB erişilemiyor: {type(exc).__name__}")
    trans = await conn.begin()
    has_cols = await conn.scalar(text(
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_name = 'segment_forecast_metrics' AND column_name = 'served'"
    ))
    if not has_cols:
        await trans.rollback()
        await conn.close()
        await engine.dispose()
        pytest.skip("segment_forecast_metrics.served yok — önce python -m src.scripts.migrate")
    factory = async_sessionmaker(bind=conn, class_=AsyncSession, expire_on_commit=False,
                                 join_transaction_mode="create_savepoint")
    monkeypatch.setattr(connection, "AsyncSessionLocal", factory)
    try:
        yield SimpleNamespace(conn=conn, factory=factory)
    finally:
        await trans.rollback()
        await conn.close()
        await engine.dispose()


@pytest.fixture
def env(trained, tmp_path, monkeypatch):
    real = get_settings()
    root = tmp_path / "models"
    shutil.copytree(trained / "models", root)
    shutil.copytree(trained / "bins", tmp_path / "bins")
    settings = SimpleNamespace(
        db=real.db, redis=real.redis,
        segment_forecast=SegmentForecastSettings(_env_file=None, artifacts_dir=str(root),
                                                 bins_dir=str(tmp_path / "bins"), tmp_dir=str(tmp_path / "tmp"),
                                                 geometry_path=str(tmp_path / "geo" / "segment_geometry.json")),
        archive=ArchiveSettings(_env_file=None, enabled=False, b2_remote="b2:bucket"),
        notify=NotifySettings(_env_file=None),
    )
    clock = {"now": _at(12, 3)}
    monkeypatch.setattr("config.settings.get_settings", lambda: settings)
    monkeypatch.setattr(sfw, "_utcnow", lambda: clock["now"])
    monkeypatch.setattr(sfw, "_forecaster", None)
    monkeypatch.setattr(sfw, "_forecaster_key", None)
    sfw._panel_cache.reset()
    yield SimpleNamespace(settings=settings, root=root, store=BinStore(tmp_path / "bins"), clock=clock)
    sfw._panel_cache.reset()


async def _copy_bins_to_db(conn, store: BinStore, lo: datetime, hi: datetime) -> int:
    df = store.read_range(pd.Timestamp(lo), pd.Timestamp(hi))
    rows = [
        {"t": r.bin_start.to_pydatetime(), "s": int(r.segment_id), "v": float(r.speed_kmh),
         "c": None if pd.isna(r.congestion_class) else int(r.congestion_class)}
        for r in df.itertuples()
    ]
    await conn.execute(text(
        "INSERT INTO segment_traffic_15m (bin_start, segment_id, speed_kmh, speed_mean, congestion_class, n_obs) "
        "VALUES (:t, :s, :v, :v, :c, 3)"
    ), rows)
    return len(rows)


async def test_segment_forecast_jobs_end_to_end(env, db, redis_client, monkeypatch):
    conn, store = db.conn, env.store
    meta_art = json.loads((env.root / "t1" / "meta.json").read_text())
    n_seg = meta_art["n_segments"]
    # bugün (10-30) 15m tablosundan okunur: 00:00 → 12:00 arası DB'de
    assert await _copy_bins_to_db(conn, store, _at(0), _at(12)) > 0

    # 1) ilk tahmin: tam panel yüklemesi, tüm anahtarlar TTL'li
    out = await sfw.generate_segment_forecasts({})
    assert out["panel_mode"] == "full" and out["n_segments"] == n_seg
    meta = json.loads(await redis_client.get("segfc:meta"))
    assert meta["version"] == "t1" and meta["origin_bin_start"] == "2026-10-30T11:45:00+00:00"
    assert meta["recent_coverage"] > 0.5
    assert meta["serving"] == meta_art["serving"]
    assert set(meta["served"]) == {"15", "60"} and set(meta["backtest"]) == {"15", "60"}
    h15 = json.loads(await redis_client.get("segfc:h:15"))
    assert len(h15["segments"]) == n_seg and h15["target_start"] == "2026-10-30T12:00:00+00:00"
    assert await redis_client.hlen("segfc:seg") == n_seg
    assert not await redis_client.exists("segfc:seg:tmp")
    assert await redis_client.exists("segfc:run:2026-10-30T11:45:00+00:00")

    # 2) aggregate: ham okumalardan 12:00 bin'i
    sample = store.read_range(pd.Timestamp(_at(12)), pd.Timestamp(_at(12, 15)))
    raw = [{"t": _at(12, m), "s": int(r.segment_id), "v": float(r.speed_kmh) + d, "c": 2}
           for r in sample.itertuples() for m, d in ((2, -1.0), (7, 0.0), (12, 1.0))]
    await conn.execute(text(
        "INSERT INTO segment_traffic (collected_at, segment_id, data_date, speed_kmh, congestion_class) "
        "VALUES (:t, :s, :t, :v, :c)"
    ), raw)
    env.clock["now"] = _at(12, 16)
    assert await sfw.aggregate_segment_bins({}) == len(sample)
    medians = (await conn.execute(text(
        "SELECT segment_id, speed_kmh FROM segment_traffic_15m WHERE bin_start = :t"
    ), {"t": _at(12)})).all()
    want = dict(zip(sample.segment_id.astype(int), sample.speed_kmh.astype(float), strict=True))
    assert len(medians) == len(sample)
    assert all(abs(v - want[s]) < 1e-3 for s, v in medians)

    # 3) sonraki tur: artımlı panel (kaydır + son 2 saati DB'den yenile)
    env.clock["now"] = _at(12, 18)
    out = await sfw.generate_segment_forecasts({})
    assert out["panel_mode"] == "incremental"
    assert json.loads(await redis_client.get("segfc:meta"))["origin_bin_start"] == "2026-10-30T12:00:00+00:00"

    # 4) açılış job'u: aynı yol, kuyruktan
    env.clock["now"] = _at(12, 33)
    assert (await sfw.segment_forecast_startup({}))["panel_mode"] == "incremental"

    # 5) online değerlendirme: 12:00 saati, ufuk başına tek satır; 90 günden eski satır silinir
    await _copy_bins_to_db(conn, store, _at(12, 15), _at(13))
    await conn.execute(text(
        "INSERT INTO segment_forecast_metrics (target_bin, horizon_min, n) VALUES (:t, 15, 1)"
    ), {"t": _at(12, day=date(2026, 7, 1))})
    env.clock["now"] = _at(13, 52)
    assert await sfw.evaluate_segment_forecasts({}) == 2
    rows = {r.horizon_min: r for r in (await conn.execute(text(
        "SELECT * FROM segment_forecast_metrics ORDER BY horizon_min"
    ))).all()}
    assert set(rows) == {15, 60}
    r15, r60 = rows[15], rows[60]
    assert r15.target_bin == _at(12) and r15.model_version == "t1"
    assert r15.served == meta_art["serving"]["15"]["kind"] and r60.served == meta_art["serving"]["60"]["kind"]
    counts = dict((await conn.execute(text(
        "SELECT bin_start, count(*) FROM segment_traffic_15m WHERE bin_start >= :lo AND bin_start < :hi GROUP BY 1"
    ), {"lo": _at(12), "hi": _at(13)})).all())
    # 15 dk: 12:00 (origin 11:45) + 12:15 (origin 12:00) + 12:30 (origin 12:15, açılış turu); 60 dk: 12:45
    assert r15.n == counts[_at(12)] + counts[_at(12, 15)] + counts[_at(12, 30)] and r60.n == counts[_at(12, 45)]
    assert r15.mae_kmh is not None and r15.persistence_mae_kmh is not None and r15.macro_f1 is not None
    assert r15.jam_n is not None

    # 6) gece export'u: depoda olmayan gün 15m'den yazılır (bugün hariç)
    store.day_path(DAY).unlink()
    env.clock["now"] = _at(0, 40, day=date(2026, 10, 31))
    assert await sfw.export_daily_segment_bins({}) == ["2026-10-30"]
    assert store.day_hours(DAY) == set(range(13))

    # 7) haftalık profil: artefakt yeniden yüklenmez, manifest geçerli kalır
    from src.segment_forecast.model import verify_manifest

    fc_before = sfw._forecaster
    env.clock["now"] = _at(2, 40, day=date(2026, 11, 2))
    info = await sfw.refresh_segment_profile({})
    assert info["excluded_days"] >= 1 and info["coverage"] > 0.05  # 10-30 artık 13 saatlik parça gün
    assert verify_manifest(env.root / "t1") == []
    assert sfw._get_forecaster() is fc_before

    # 8) B2 yedeği (sahte yükleme): işaret yazılır, ikinci kez yüklenmez
    env.settings.archive = ArchiveSettings(_env_file=None, enabled=True, b2_remote="b2:bucket")
    uploads = []

    async def fake_backup(files, remote_dir, archive_settings, staging_root=None):
        uploads.append(remote_dir)
        return []

    assert (await sfw.backup_segment_artifact({}, backup=fake_backup))["status"] == "yedeklendi"
    assert (await sfw.backup_segment_artifact({}, backup=fake_backup))["status"] == "zaten yedekli"
    assert uploads == ["b2:bucket/models/segment/t1"]

    # 9) API: Redis + segment_forecast_metrics
    from src.api.v1.routes import segment_forecast

    async def getter():
        return redis_client

    monkeypatch.setattr(segment_forecast, "get_redis", getter)
    monkeypatch.setattr(segment_forecast, "AsyncSessionLocal", db.factory)
    app = FastAPI()
    app.include_router(segment_forecast.router, prefix="/api/v1")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        r = await client.get("/api/v1/segments/forecast", params={"horizon": 60})
        assert r.status_code == 200 and len(r.json()["segments"]) == n_seg
        assert (await client.get("/api/v1/segments/forecast", params={"horizon": 30})).status_code == 422
        seg_id = r.json()["segments"][0][0]
        one = (await client.get(f"/api/v1/segments/forecast/segment/{seg_id}")).json()
        assert [f["horizon_min"] for f in one["forecasts"]] == [15, 60]
        m = (await client.get("/api/v1/segments/forecast/metrics", params={"hours": 2160})).json()
        by_h = {h["horizon_min"]: h for h in m["horizons"]}
        assert by_h[15]["n"] == r15.n and by_h[15]["mae_kmh"] == pytest.approx(r15.mae_kmh, abs=1e-3)
        assert by_h[15]["model_versions"] == ["t1"] and set(m["backtest"]) == {"15", "60"}

    # 10) segfc anahtarlarının hepsi TTL'li (volatile-lru yalnız bunları atabilir)
    keys = [k async for k in redis_client.scan_iter("segfc:*")]
    ttls = {k: await redis_client.ttl(k) for k in keys}
    assert keys and all(t > 0 for t in ttls.values()), ttls
    assert len([k for k in keys if k.startswith("segfc:run:")]) == 3


async def test_trainer_round_writes_ttl_state_to_real_redis(env, db, redis_client, monkeypatch):
    """Faz 6c: geometri gerçek DB'den dosyaya yazılır; şampiyonun eğitim sonrası verisi yokken trainer karar vermez;
    durum gerçek Redis'e TTL'li yazılır."""
    from src.segment_forecast import trainer as tr
    from src.services.monitor_checks import check_segment_trainer

    monkeypatch.setattr(tr, "mem_available_gib", lambda: 6.0)
    opts = tr.options_from_settings(env.settings.segment_forecast)
    opts.days, opts.threads, opts.version = 40, 2, "t2"
    opts.train_overrides = dict(horizons_min=[15, 60], test_days=3, val_days=3, max_train_rows=20_000,
                                learning_rate=0.2, num_leaves=15, max_rounds=40, early_stopping=10, refit=False)
    now = datetime(2026, 11, 2, 1, 30, tzinfo=UTC)
    state = await tr.run_trainer(env.settings, opts, redis=redis_client, now=now)

    in_db = await db.conn.scalar(text("SELECT count(*) FROM segment_geometry"))
    if not in_db:
        pytest.skip("dev DB'de segment_geometry boş")
    geo_path = Path(env.settings.segment_forecast.geometry_path)
    assert state["geometry"]["source"] == "db" and state["geometry"]["file_segments"] == in_db
    assert len(json.loads(geo_path.read_text())) == in_db
    assert state["status"] == "tamam" and state["evaluation"]["decision"] == tr.DECISION_NONE
    assert state["evaluation"]["champion"] == "t1" and (env.root / "LATEST").read_text().strip() == "t1"
    ttl = await redis_client.ttl(tr.REDIS_KEY)
    assert 0 < ttl <= int(tr.REDIS_TTL.total_seconds())
    saved = await tr.read_state(redis_client, env.root)
    assert saved["last_ok_at"] == now.isoformat() and saved["version"] == "t2"
    ref, source = tr.last_ok_reference(saved, None)
    assert check_segment_trainer(True, ref, source, now + timedelta(days=36), timedelta(days=35)).level is not None
