"""Faz 3a gerçek dev DB ile (pytest -m integration).

Gereken: docker/docker-compose.dev.yml timescaledb (5433), migration 0017 uygulanmış.
Tüm yazmalar tek bir transaction içinde yapılır ve test sonunda geri alınır; sentetik veriler
gerçek veriyle çakışmasın diye 2020 tarihli ve 99xxxx segment id'li.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import httpx
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from config.settings import get_settings
from src.infrastructure.database import connection
from src.segment_forecast.ingest import aggregate_files
from src.segment_forecast.store import BinStore
from src.services import location_measurements as lm
from src.services import segment_forecast_worker as sfw

pytestmark = pytest.mark.integration

UTC = timezone.utc
DAY = date(2020, 1, 6)
T0 = datetime(2020, 1, 6, 10, tzinfo=UTC)


@pytest.fixture
async def session_factory(monkeypatch):
    engine = create_async_engine(get_settings().db.url)
    try:
        conn = await engine.connect()
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"Dev DB erişilemiyor: {type(exc).__name__}")
    trans = await conn.begin()
    has_cols = await conn.scalar(text(
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_name = 'traffic_locations' AND column_name = 'segment_ids'"
    ))
    if not has_cols:
        await trans.rollback()
        await conn.close()
        await engine.dispose()
        pytest.skip("traffic_locations.segment_ids yok — önce python -m src.scripts.migrate")
    factory = async_sessionmaker(
        bind=conn, class_=AsyncSession, expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    monkeypatch.setattr(connection, "AsyncSessionLocal", factory)
    try:
        yield factory
    finally:
        await trans.rollback()
        await conn.close()
        await engine.dispose()


def _t(minute: int, second: int = 0) -> datetime:
    return T0 + timedelta(minutes=minute, seconds=second)


# (collected_at, segment_id, speed_kmh, congestion_class)
RAW = [
    # çift sayıda gözlem: medyan (20+30)/2 = 25, sınıf medyanı (alt) 2
    (_t(0), 990001, 10.0, 1), (_t(4), 990001, 20.0, 2), (_t(8), 990001, 30.0, 3), (_t(12), 990001, 40.0, 4),
    # bin sınırı: tam 10:15:00 → 10:15 bin'i; 10:14:59 → 10:00 bin'i
    (_t(14, 59), 990002, 50.0, 1), (_t(15), 990002, 60.0, 2), (_t(29, 59), 990002, 70.0, 3),
    # hız filtresi: 0 ve 181 atılır, 1 ve 180 kalır
    (_t(30), 990003, 0.0, 1), (_t(31), 990003, 1.0, 2), (_t(32), 990003, 180.0, 3), (_t(33), 990003, 181.0, 4),
    # sınıfı tamamen null olan bin ve kısmen null olan bin
    (_t(45), 990004, 33.0, None), (_t(50), 990004, 35.0, None),
    (_t(45), 990005, 44.0, None), (_t(46), 990005, 46.0, 3), (_t(47), 990005, 48.0, 1),
]


def _write_parquet(path, rows) -> None:
    coll, sid, spd, cc = zip(*rows, strict=True)
    pq.write_table(pa.table({
        "collected_at": pa.array(coll, type=pa.timestamp("us", tz="UTC")),
        "segment_id": pa.array(sid, pa.int32()),
        "data_date": pa.array([None] * len(rows), pa.timestamp("us", tz="UTC")),
        "speed_kmh": pa.array(spd, pa.float32()),
        "congestion_class": pa.array(cc, pa.int16()),
        "data_type": pa.array(["R"] * len(rows)),
        "data_time": pa.array(["00:00"] * len(rows)),
    }), path)


def _norm(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["bin_start"] = pd.to_datetime(df["bin_start"], utc=True)
    df["segment_id"] = df["segment_id"].astype("int64")
    df["speed_kmh"] = df["speed_kmh"].astype("float64").round(4)
    df["speed_mean"] = df["speed_mean"].astype("float64").round(4)
    df["congestion_class"] = df["congestion_class"].astype("Int64")
    df["n_obs"] = df["n_obs"].astype("int64")
    return df.sort_values(["segment_id", "bin_start"]).reset_index(drop=True)


async def test_duckdb_and_postgres_aggregation_are_identical(session_factory, tmp_path):
    async with session_factory() as session:
        await session.execute(text(
            "INSERT INTO segment_traffic (collected_at, segment_id, speed_kmh, congestion_class) "
            "VALUES (:t, :s, :v, :c)"
        ), [{"t": t, "s": s, "v": v, "c": c} for t, s, v, c in RAW])
        await session.commit()
    await sfw._aggregate_window(T0, T0 + timedelta(hours=1))
    async with session_factory() as session:
        rows = (await session.execute(text(
            "SELECT bin_start, segment_id, speed_kmh, speed_mean, congestion_class, n_obs "
            "FROM segment_traffic_15m WHERE segment_id BETWEEN 990001 AND 990005"
        ))).all()
    pg = _norm(pd.DataFrame(rows, columns=["bin_start", "segment_id", "speed_kmh", "speed_mean",
                                           "congestion_class", "n_obs"]))

    raw_file = tmp_path / "raw.parquet"
    _write_parquet(raw_file, RAW)
    duck = _norm(aggregate_files([raw_file], 15, threads=2, memory_limit="256MB",
                                 spill_dir=tmp_path / "spill").to_pandas())

    pd.testing.assert_frame_equal(pg, duck)
    by = {(r.segment_id, r.bin_start.minute): r for r in pg.itertuples()}
    assert by[(990001, 0)].speed_kmh == 25.0 and by[(990001, 0)].congestion_class == 2
    assert by[(990001, 0)].n_obs == 4
    assert (by[(990002, 0)].n_obs, by[(990002, 15)].n_obs) == (1, 2)
    assert by[(990003, 30)].speed_kmh == 90.5 and by[(990003, 30)].n_obs == 2
    assert pd.isna(by[(990004, 45)].congestion_class) and by[(990004, 45)].n_obs == 2
    assert by[(990005, 45)].congestion_class == 1 and by[(990005, 45)].n_obs == 3


async def _mapped(session_factory):
    async with session_factory() as session:
        locations = await lm.load_mapped_locations(session)
    by_code = {loc.code: loc for loc in locations}
    assert set(by_code) >= {"FSM_AVRUPA", "FSM_AVRUPA_DONUS", "D100_15TEMMUZ_AVRUPA", "D100_15TEMMUZ_AVRUPA_DONUS"}
    return by_code


async def _insert_bins(session_factory, rows) -> None:
    async with session_factory() as session:
        await session.execute(text(
            "INSERT INTO segment_traffic_15m (bin_start, segment_id, speed_kmh, n_obs) VALUES (:b, :s, :v, 3)"
        ), [{"b": b, "s": s, "v": v} for b, s, v in rows])
        await session.commit()


async def test_migration_0017_mapping_and_bearing(session_factory):
    async with session_factory() as session:
        rows = (await session.execute(text(
            "SELECT code, segment_ids, segment_bearing, mapping_updated_at "
            "FROM traffic_locations WHERE segment_ids IS NOT NULL ORDER BY code"
        ))).all()
    got = {r.code: r.segment_ids for r in rows}
    assert got == {
        "D100_15TEMMUZ_AVRUPA": [10444], "D100_15TEMMUZ_AVRUPA_DONUS": [444],
        "FSM_AVRUPA": [472], "FSM_AVRUPA_DONUS": [10472],
    }
    assert all(r.mapping_updated_at is not None for r in rows)
    bearings = {r.code: r.segment_bearing for r in rows}
    if bearings["FSM_AVRUPA"] is not None:  # geometri senkronlu DB'de dolu
        assert 45 < bearings["FSM_AVRUPA"] < 135          # Avrupa → Anadolu: doğu
        assert 225 < bearings["FSM_AVRUPA_DONUS"] < 315


async def test_materialize_sql_matches_pandas_and_respects_seed_rows(session_factory):
    locs = await _mapped(session_factory)
    fsm, donus = locs["FSM_AVRUPA"], locs["FSM_AVRUPA_DONUS"]
    rows = []
    for q, speed in enumerate([40.0, 50.0, 60.0, 70.0]):          # 10:00 saati, 4 bin
        rows.append((T0 + timedelta(minutes=15 * q), fsm.segment_ids[0], speed))
    rows.append((T0 + timedelta(hours=1), fsm.segment_ids[0], 80.0))  # 11:00 tek bin → yazılmaz
    for q in range(3):                                              # dönüş 10:00, 3 bin
        rows.append((T0 + timedelta(minutes=15 * q), donus.segment_ids[0], 30.0 + q))
    await _insert_bins(session_factory, rows)

    mapped = list(locs.values())
    async with session_factory() as session:
        sql_rows = await lm.hourly_from_15m(session, mapped, T0, T0 + timedelta(hours=2))
    frame = pd.DataFrame(rows, columns=["bin_start", "segment_id", "speed_kmh"])
    frame["bin_start"] = pd.to_datetime(frame["bin_start"], utc=True)
    pandas_rows = lm.hourly_from_bins(frame, mapped)

    def key(r):
        return (r.location_id, r.hour)

    assert sorted(sql_rows, key=key) == sorted(pandas_rows, key=key)

    # aynı saatte elle yüklenmiş seed satırı varsa ona dokunulmaz
    async with session_factory() as session:
        await session.execute(text(
            "INSERT INTO traffic_measurements (time, location_id, average_speed, direction, source) "
            "VALUES (:t, :l, 11.0, 'anadolu_to_avrupa', 'csv_seed')"
        ), {"t": T0, "l": donus.id})
        await session.commit()

    assert await lm.materialize_range(session_factory, T0, T0 + timedelta(hours=2)) == 2
    assert await lm.materialize_range(session_factory, T0, T0 + timedelta(hours=2)) == 2   # idempotent
    async with session_factory() as session:
        got = (await session.execute(text(
            "SELECT location_id, time, average_speed, density_index, direction, source, vehicle_count "
            "FROM traffic_measurements WHERE time >= :lo AND time < :hi ORDER BY location_id"
        ), {"lo": T0, "hi": T0 + timedelta(hours=2)})).all()
    assert [(r.location_id, r.time, r.average_speed, r.source) for r in got] == [
        (fsm.id, T0, 55.0, "tkm_segment"), (donus.id, T0, 11.0, "csv_seed"),
    ]
    assert got[0].direction == "avrupa_to_anadolu" and got[0].density_index == pytest.approx(0.5417)
    assert got[0].vehicle_count is None


async def test_backfill_fills_from_15m_and_bin_store(session_factory, tmp_path):
    locs = await _mapped(session_factory)
    fsm, donus = locs["FSM_AVRUPA"], locs["FSM_AVRUPA_DONUS"]
    await _insert_bins(session_factory, [
        (T0 + timedelta(minutes=15 * q), fsm.segment_ids[0], 60.0) for q in range(4)
    ])
    store = BinStore(tmp_path / "bins")
    times = pd.date_range("2020-01-06T00:00Z", periods=96, freq="15min")
    store.write_day(DAY, pa.Table.from_pandas(pd.DataFrame({
        "bin_start": times,
        "segment_id": np.int32(donus.segment_ids[0]),
        "speed_kmh": np.float32(45.0),
    }), preserve_index=False))

    lo, hi = datetime(2020, 1, 6, tzinfo=UTC), datetime(2020, 1, 7, tzinfo=UTC)
    report = await lm.backfill_missing(session_factory, lo, hi, store)
    n_mapped = len(locs)
    assert report.missing_before == 24 * n_mapped
    assert report.filled == {"segment_traffic_15m": 1, "bin_store": 24, "local_archive": 0, "b2": 0}
    assert report.missing_after == 24 * n_mapped - 25

    again = await lm.backfill_missing(session_factory, lo, hi, store)
    assert again.missing_before == report.missing_after
    assert again.filled == {"segment_traffic_15m": 0, "bin_store": 0, "local_archive": 0, "b2": 0}


async def test_api_reads_mapping_from_db(session_factory):
    from src.api.v1.routes import predictions, traffic

    now = datetime.now(UTC)
    async with session_factory() as session:
        await session.execute(text(
            "INSERT INTO segment_traffic (collected_at, segment_id, speed_kmh) VALUES (:t, :s, :v) "
            "ON CONFLICT DO NOTHING"
        ), [{"t": now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=2, minutes=m),
             "s": 990010, "v": 60.0} for m in (0, 5)])
        await session.execute(text(
            "UPDATE traffic_locations SET segment_ids = ARRAY[990010, 472] WHERE code = 'FSM_AVRUPA'"
        ))
        await session.commit()

    app = FastAPI()
    app.include_router(traffic.router, prefix="/api/v1")
    app.include_router(predictions.router, prefix="/api/v1")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        loc = (await client.get("/api/v1/locations/FSM_AVRUPA")).json()
        assert loc["segment_id"] == 990010 and loc["segment_ids"] == [990010, 472]
        kumkapi = (await client.get("/api/v1/locations/KUMKAPI")).json()
        assert kumkapi["segment_id"] is None and kumkapi["segment_ids"] == []

        cmp = (await client.get("/api/v1/predictions/FSM_AVRUPA/comparison")).json()
        assert cmp["actual"], cmp   # yeni eşlemedeki 990010 segmentinin verisi geldi
