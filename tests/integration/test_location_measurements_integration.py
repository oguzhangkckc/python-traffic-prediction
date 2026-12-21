"""Faz 3a gerçek dev DB ile (pytest -m integration).

Gereken: docker/docker-compose.dev.yml timescaledb (5433), migration 0019 uygulanmış.
Tüm yazmalar tek bir transaction içinde yapılır ve test sonunda geri alınır; sentetik veriler
gerçek veriyle çakışmasın diye 2020 tarihli ve 99xxxx segment id'li.
"""

from __future__ import annotations

import json
import math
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
from src.infrastructure.notify import Level
from src.services import location_measurements as lm
from src.services import location_worker as lw
from src.services.location_mapping import bearing_diff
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
    assert set(by_code) >= {"FSM_AVRUPA", "FSM_AVRUPA_DONUS", "D100_15TEMMUZ_AVRUPA", "D100_15TEMMUZ_AVRUPA_DONUS",
                            "D100_KARTAL", "D100_KARTAL_DONUS", "KUMKAPI", "KUMKAPI_DONUS"}
    return by_code


async def _insert_bins(session_factory, rows) -> None:
    async with session_factory() as session:
        await session.execute(text(
            "INSERT INTO segment_traffic_15m (bin_start, segment_id, speed_kmh, n_obs) VALUES (:b, :s, :v, 3)"
        ), [{"b": b, "s": s, "v": v} for b, s, v in rows])
        await session.commit()


async def test_migrations_0017_0019_mapping_and_bearing(session_factory):
    async with session_factory() as session:
        rows = (await session.execute(text(
            "SELECT code, segment_ids, segment_bearing, mapping_updated_at "
            "FROM traffic_locations WHERE segment_ids IS NOT NULL ORDER BY code"
        ))).all()
    got = {r.code: r.segment_ids for r in rows}
    assert got == {
        "CAGLAYAN": [1746], "CAGLAYAN_DONUS": [11746],
        "D100_15TEMMUZ_AVRUPA": [442, 443], "D100_15TEMMUZ_AVRUPA_DONUS": [10443, 10442],
        "D100_KARTAL": [325], "D100_KARTAL_DONUS": [10325],
        "D100_KOZYATAGI": [314], "D100_KOZYATAGI_DONUS": [10314],
        "FSM_AVRUPA": [472], "FSM_AVRUPA_DONUS": [10472],
        "KUMKAPI": [2095], "KUMKAPI_DONUS": [12095],
    }
    assert all(r.mapping_updated_at is not None for r in rows)
    bearings = {r.code: r.segment_bearing for r in rows}
    if bearings["FSM_AVRUPA"] is not None:  # geometri senkronlu DB'de dolu
        assert 45 < bearings["FSM_AVRUPA"] < 135          # Avrupa → Anadolu: doğu
        for code in got:
            if not code.endswith("_DONUS"):
                assert bearing_diff(bearings[code], bearings[f"{code}_DONUS"]) > 135, code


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
        await session.execute(text("UPDATE traffic_locations SET segment_ids = NULL WHERE code = 'KUMKAPI'"))
        await session.commit()

    app = FastAPI()
    app.include_router(traffic.router, prefix="/api/v1")
    app.include_router(predictions.router, prefix="/api/v1")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        loc = (await client.get("/api/v1/locations/FSM_AVRUPA")).json()
        assert loc["segment_id"] == 990010 and loc["segment_ids"] == [990010, 472]
        assert loc["free_flow_kmh"] is None or loc["free_flow_kmh"] > 0  # gerçek percentile_cont sorgusu
        kumkapi = (await client.get("/api/v1/locations/KUMKAPI")).json()
        assert kumkapi["segment_id"] is None and kumkapi["segment_ids"] == []

        cmp = (await client.get("/api/v1/predictions/FSM_AVRUPA/comparison")).json()
        assert cmp["actual"], cmp   # yeni eşlemedeki 990010 segmentinin verisi geldi


# ── Faz 3b ────────────────────────────────────────────────────────────────────

async def test_recompute_history_rewrites_with_new_segments(session_factory, tmp_path):
    locs = await _mapped(session_factory)
    fwd, back = locs["D100_15TEMMUZ_AVRUPA"], locs["D100_15TEMMUZ_AVRUPA_DONUS"]
    rows = []
    for q in range(4):
        b = T0 + timedelta(minutes=15 * q)
        rows += [(b, 10444, 20.0), (b, 442, 60.0), (b, 443, 70.0), (b, 444, 80.0), (b, 10443, 30.0)]
    await _insert_bins(session_factory, rows)
    async with session_factory() as session:
        await session.execute(text(
            "INSERT INTO traffic_measurements (time, location_id, average_speed, direction, source) VALUES "
            "(:t, :f, 20.0, 'avrupa_to_anadolu', 'tkm_segment'), "
            "(:t, :b, 80.0, 'anadolu_to_avrupa', 'tkm_segment'), "
            "(:t2, :f, 33.0, 'avrupa_to_anadolu', 'csv_seed')"
        ), {"t": T0, "t2": T0 + timedelta(hours=1), "f": fwd.id, "b": back.id})
        await session.commit()
    store = BinStore(tmp_path / "bins")
    times = pd.date_range("2020-01-06T11:00Z", periods=4, freq="15min")
    store.write_day(DAY, pa.Table.from_pandas(pd.DataFrame({
        "bin_start": list(times) * 2,
        "segment_id": np.array([442] * 4 + [10442] * 4, dtype=np.int32),
        "speed_kmh": np.float32(50.0),
    }), preserve_index=False))

    codes = [fwd.code, back.code]
    lo, hi = datetime(2020, 1, 6, tzinfo=UTC), datetime(2020, 1, 7, tzinfo=UTC)
    report = await lm.recompute_history(session_factory, store, codes, lo, hi)
    assert report.written == {"segment_traffic_15m": 2, "bin_store": 1}
    assert (report.changed, report.unchanged, report.added) == (2, 0, 1)
    assert report.values[(fwd.id, T0)] == (20.0, 65.0)
    assert report.values[(back.id, T0)] == (80.0, 30.0)
    async with session_factory() as session:
        got = dict((await session.execute(text(
            "SELECT location_id::text || '@' || to_char(time AT TIME ZONE 'UTC', 'HH24'), average_speed "
            "FROM traffic_measurements WHERE location_id IN (:f, :b) AND time >= :lo AND time < :hi"
        ), {"f": fwd.id, "b": back.id, "lo": lo, "hi": hi})).all())
    assert got == {f"{fwd.id}@10": 65.0, f"{back.id}@10": 30.0, f"{fwd.id}@11": 33.0, f"{back.id}@11": 50.0}

    again = await lm.recompute_history(session_factory, store, codes, lo, hi)
    assert (again.changed, again.unchanged, again.added) == (0, 3, 0)


GUARD_NOW = datetime(2020, 2, 3, 5, 0, tzinfo=UTC)


class _Alerts:
    def __init__(self):
        self.calls = []

    async def fire(self, key, level, title, detail):
        self.calls.append(("fire", key, level, detail))
        return True

    async def resolve(self, key):
        self.calls.append(("resolve", key))
        return False

    async def notify_event(self, level, title, detail):
        self.calls.append(("event", title, level, detail))
        return True


def _line_through(lat, lon, bearing, half_m=60.0):
    dy = half_m * math.cos(math.radians(bearing)) / 111_320
    dx = half_m * math.sin(math.radians(bearing)) / (111_320 * math.cos(math.radians(lat)))
    return [[lat - dy, lon - dx], [lat + dy, lon + dx]]


LIVE_AT = GUARD_NOW - timedelta(hours=1)


async def _healthy_network(session_factory, locs, drop: int, live_share: int = 1) -> None:
    """Düşürülen segment dışında her eşlemeli segment geometride; geometrideki her segment (live_share=2
    ise yarısı) LIVE_AT'te veri vermiş: kapsama kapısı gerçek ağdaki gibi geçilir."""
    ids = sorted({s for loc in locs.values() for s in loc.segment_ids} - {drop})
    async with session_factory() as session:
        await session.execute(text(
            "INSERT INTO segment_geometry (segment_id, coordinates) VALUES (:s, CAST(:c AS jsonb)) "
            "ON CONFLICT (segment_id) DO NOTHING"
        ), [{"s": s, "c": json.dumps([[41.0, 29.0], [41.001, 29.001]])} for s in ids])
        await session.execute(text("DELETE FROM segment_geometry WHERE segment_id = :s"), {"s": drop})
        await session.execute(text(
            "INSERT INTO segment_traffic_15m (bin_start, segment_id, speed_kmh, n_obs) "
            "SELECT :b, segment_id, 50.0, 3 FROM segment_geometry "
            "WHERE segment_id % :k = 0 OR segment_id = ANY(:ids) ON CONFLICT DO NOTHING"
        ), {"b": LIVE_AT, "k": live_share, "ids": ids})
        await session.commit()


async def _silence_near(session_factory, lat: float, lon: float, keep: set[int]) -> None:
    """Noktanın 250 m'sindeki (keep dışındaki) segmentlerin LIVE_AT verisini sil: aday kalmasın."""
    from src.services.location_mapping import find_candidates

    async with session_factory() as session:
        geometry = [(int(r.segment_id), lw._coords(r.coordinates), r.district)
                    for r in (await session.execute(text(lw._ALL_GEOMETRY_SQL))).all()]
        near = [c.segment_id for c in find_candidates((lat, lon), geometry, 250.0) if c.segment_id not in keep]
        await session.execute(text(
            "DELETE FROM segment_traffic_15m WHERE bin_start = :b AND segment_id = ANY(:ids)"
        ), {"b": LIVE_AT, "ids": near})
        await session.commit()


def _guard(session_factory, alerts, now=None):
    cfg = get_settings().location_guard
    return lw.guard_mappings(session_factory, alerts, now or GUARD_NOW,
                             min_coverage=cfg.min_coverage, max_remaps=cfg.max_remaps)


async def test_guard_remaps_lost_segment_with_warning(session_factory):
    """Kabul kriteri: bir segment ID'yi geometriden sil → yeniden eşleme + alarm."""
    locs = await _mapped(session_factory)
    kartal = locs["D100_KARTAL"]
    await _healthy_network(session_factory, locs, drop=325)
    async with session_factory() as session:
        lat, lon = (await session.execute(text(
            "SELECT lat, lon FROM traffic_locations WHERE id = :id"), {"id": kartal.id})).one()
        await session.execute(text(
            "UPDATE traffic_locations SET segment_bearing = 112.0 WHERE id = :id"), {"id": kartal.id})
        await session.execute(text(
            "INSERT INTO segment_geometry (segment_id, coordinates) VALUES (:s, CAST(:c AS jsonb))"
        ), [
            {"s": 990100, "c": json.dumps(_line_through(lat, lon, 292.0))},   # en yakın ama ters yön
            {"s": 990101, "c": json.dumps(_line_through(lat, lon, 115.0))},
            {"s": 990102, "c": json.dumps(_line_through(lat, lon, 112.0))},   # uygun ama verisiz
        ])
        await session.commit()
    await _insert_bins(session_factory, [(GUARD_NOW - timedelta(hours=2), s, 40.0) for s in (990100, 990101)])

    alerts = _Alerts()
    out = await _guard(session_factory, alerts)
    assert out["remapped"] == [{"code": "D100_KARTAL", "old": [325], "new": [990101]}]
    assert out["unresolved"] == []
    events = [c for c in alerts.calls if c[0] == "event"]
    assert len(events) == 1 and events[0][2] is Level.WARNING
    assert "325 → 990101" in events[0][3]
    assert ("resolve", "location_mapping:D100_KARTAL") in alerts.calls
    assert not [c for c in alerts.calls if c[0] == "fire"]
    async with session_factory() as session:
        ids, bearing, updated = (await session.execute(text(
            "SELECT segment_ids, segment_bearing, mapping_updated_at FROM traffic_locations WHERE id = :id"
        ), {"id": kartal.id})).one()
    assert ids == [990101] and bearing == pytest.approx(112.0) and updated is not None

    again = await _guard(session_factory, _Alerts())
    assert again["remapped"] == [] and again["unresolved"] == []


async def test_guard_without_candidate_keeps_mapping_and_fires_critical(session_factory):
    locs = await _mapped(session_factory)
    kumkapi = locs["KUMKAPI"]
    await _healthy_network(session_factory, locs, drop=2095)
    async with session_factory() as session:
        await session.execute(text(
            "UPDATE traffic_locations SET segment_bearing = 99.0 WHERE id = :id"), {"id": kumkapi.id})
        lat, lon = (await session.execute(text(
            "SELECT lat, lon FROM traffic_locations WHERE id = :id"), {"id": kumkapi.id})).one()
        await session.commit()
    await _silence_near(session_factory, lat, lon, keep=set(locs["KUMKAPI_DONUS"].segment_ids))

    alerts = _Alerts()
    out = await _guard(session_factory, alerts)
    assert out["unresolved"] == ["KUMKAPI"] and out["remapped"] == []
    fires = [c for c in alerts.calls if c[0] == "fire"]
    assert [(c[1], c[2]) for c in fires] == [("location_mapping:KUMKAPI", Level.CRITICAL)]
    assert "Eşleme silinmedi" in fires[0][3]
    async with session_factory() as session:
        ids = await session.scalar(text("SELECT segment_ids FROM traffic_locations WHERE id = :id"),
                                   {"id": kumkapi.id})
    assert ids == [2095]


async def test_guard_skips_when_no_live_data_at_all(session_factory):
    alerts = _Alerts()
    out = await _guard(session_factory, alerts, datetime(2019, 6, 1, tzinfo=UTC))
    assert "skipped" in out and alerts.calls == []


async def test_guard_low_coverage_writes_nothing(session_factory):
    locs = await _mapped(session_factory)
    await _healthy_network(session_factory, locs, drop=325, live_share=2)   # geometrinin ~yarısı canlı
    alerts = _Alerts()
    out = await _guard(session_factory, alerts)
    assert out["skipped"].startswith("kapsama %") and 0.3 < out["coverage"] < 0.7
    assert alerts.calls == []
    async with session_factory() as session:
        ids = await session.scalar(text("SELECT segment_ids FROM traffic_locations WHERE code = 'D100_KARTAL'"))
    assert ids == [325]


async def test_coverage_counts_only_live_segments_in_geometry(session_factory):
    """Pi, 2026-12-20: kapsama 1.053 — segment_geometry'de olmayan canlı segmentler de paya giriyordu."""
    from src.services.location_guard import LIVE_WINDOW, coverage_ratio

    locs = await _mapped(session_factory)
    await _healthy_network(session_factory, locs, drop=325)          # geometrideki her segment canlı
    extra = [990_100 + i for i in range(50)]
    params = {"since": GUARD_NOW - LIVE_WINDOW, "now": GUARD_NOW}
    async with session_factory() as session:
        await session.execute(text("DELETE FROM segment_geometry WHERE segment_id = ANY(:ids)"), {"ids": extra})
        await session.execute(text(
            "INSERT INTO segment_traffic_15m (bin_start, segment_id, speed_kmh, n_obs) "
            "SELECT :b, s, 50.0, 3 FROM unnest(CAST(:ids AS integer[])) AS s ON CONFLICT DO NOTHING"
        ), {"b": LIVE_AT, "ids": extra})
        live, geometry = (await session.execute(text(lw._COVERAGE_SQL), params)).one()
        raw = await session.scalar(text(
            "SELECT count(DISTINCT segment_id) FROM segment_traffic_15m "
            "WHERE bin_start >= :since AND bin_start < :now AND speed_kmh IS NOT NULL"), params)
        await session.commit()
    assert raw >= geometry + len(extra)                              # eski pay geometriyi aşardı
    assert live == geometry and coverage_ratio(live, geometry) == 1.0

    out = await _guard(session_factory, _Alerts())
    assert out["coverage"] == 1.0


async def test_export_hours_sql_matches_distinct_date_trunc(session_factory):
    from src.services import segment_forecast_worker as sfw

    await _insert_bins(session_factory, [
        (T0, 990001, 50.0), (T0 + timedelta(minutes=45), 990002, 50.0), (T0 + timedelta(hours=2), 990001, 50.0),
    ])
    lo, hi = datetime(2020, 1, 6, tzinfo=UTC), datetime(2020, 1, 7, tzinfo=UTC)
    got = await sfw._db_bin_hours(lo, hi)
    async with session_factory() as session:
        expected = {r[0] for r in (await session.execute(text(
            "SELECT DISTINCT date_trunc('hour', bin_start) FROM segment_traffic_15m "
            "WHERE bin_start >= :lo AND bin_start < :hi"), {"lo": lo, "hi": hi})).all()}
    assert got == expected == {T0, T0 + timedelta(hours=2)}


async def _deactivate_models(session_factory) -> None:
    # dev DB'de gerçek retrain koşusundan aktif tkm modelleri olabilir; o zaman karar tahminden değil profilden
    async with session_factory() as session:
        await session.execute(text("UPDATE model_registry SET is_active = FALSE WHERE is_active"))
        await session.commit()


async def test_swap_check_reads_24h_predictions_and_tkm_actuals(session_factory):
    locs = await _mapped(session_factory)
    fwd, back = locs["KUMKAPI"], locs["KUMKAPI_DONUS"]
    await _deactivate_models(session_factory)
    hi = GUARD_NOW.replace(minute=0)
    hours = [hi - timedelta(hours=h) for h in range(1, 81)]
    preds, actuals = [], []
    for t in hours:
        for loc, pred, actual in ((fwd, 30.0, 70.0), (back, 70.0, 32.0)):   # ölçümler ters yönden
            preds.append({"c": t - timedelta(hours=24), "t": t, "l": loc.id, "p": pred})
            preds.append({"c": t - timedelta(hours=30), "t": t, "l": loc.id, "p": actual})   # eski tahmin
            actuals.append({"t": t, "l": loc.id, "v": actual})
    async with session_factory() as session:
        await session.execute(text(
            "INSERT INTO predictions (created_at, target_time, location_id, horizon_hours, predicted_speed, "
            "density_index) VALUES (:c, :t, :l, 24, :p, 0.5)"
        ), preds)
        await session.execute(text(
            "INSERT INTO traffic_measurements (time, location_id, average_speed, direction, source) "
            "VALUES (:t, :l, :v, 'avrupa_to_anadolu', 'tkm_segment')"
        ), actuals)
        await session.commit()

    alerts = _Alerts()
    out = await lw.check_direction_swaps(session_factory, alerts, GUARD_NOW)
    by_pair = {tuple(r["pair"]): r for r in out}
    kumkapi = by_pair[("KUMKAPI", "KUMKAPI_DONUS")]
    assert kumkapi["n"] == 80   # her saat için en son (24 sa önce) yapılmış tahmin
    assert kumkapi["suspect"] is True
    assert kumkapi["mae_direct"] == [40.0, 38.0] and kumkapi["mae_swapped"] == [2.0, 0.0]
    fires = [c for c in alerts.calls if c[0] == "fire"]
    assert [(c[1], c[2]) for c in fires] == [("location_swap:KUMKAPI", Level.WARNING)]
    assert by_pair[("D100_KARTAL", "D100_KARTAL_DONUS")]["n"] == 0
    assert ("resolve", "location_swap:D100_KARTAL") not in alerts.calls
    assert kumkapi["basis"] == "tahmin"


async def test_swap_check_uses_detector_profile_once_pair_is_retrained(session_factory):
    from src.data.repositories.model_registry_repository import ModelRegistryRepository
    from src.services.direction_profile import SUSPECT, load_reference
    from src.services.model_store import SOURCE_TKM

    locs = await _mapped(session_factory)
    fwd, back = locs["KUMKAPI"], locs["KUMKAPI_DONUS"]
    await _deactivate_models(session_factory)
    ref = load_reference()
    rows = []
    for day in pd.bdate_range("2020-01-20", "2020-01-31"):
        for hour in range(24):
            t = (day + pd.Timedelta(hours=hour)).tz_localize("Europe/Istanbul").tz_convert("UTC").to_pydatetime()
            # her yöne karşı yönün 2025 profili yazılır: eşleme takaslı
            for loc, code in ((fwd, "KUMKAPI_DONUS"), (back, "KUMKAPI")):
                rows.append({"t": t, "l": loc.id, "v": float(ref[code].speed[hour])})
    async with session_factory() as session:
        await session.execute(text(
            "INSERT INTO traffic_measurements (time, location_id, average_speed, direction, source) "
            "VALUES (:t, :l, :v, 'avrupa_to_anadolu', 'tkm_segment')"
        ), rows)
        repo = ModelRegistryRepository(session, get_settings().prediction.default_model)
        await repo.register(fwd.id, "KUMKAPI", "2020.02.01.0000", {"source": SOURCE_TKM})
        assert await repo.activate(fwd.id, "2020.02.01.0000")
        await session.commit()

    alerts = _Alerts()
    out = await lw.check_direction_swaps(session_factory, alerts, GUARD_NOW)
    kumkapi = {tuple(r["pair"]): r for r in out}[("KUMKAPI", "KUMKAPI_DONUS")]
    assert kumkapi["basis"] == "dedektör profili"
    assert kumkapi["n"] == 0   # tahmin yok: tahmine dayalı kontrol karar veremezdi
    assert kumkapi["profile"]["decision"] == SUSPECT and kumkapi["profile"]["cur_days"] == [10, 10]
    fires = [c for c in alerts.calls if c[0] == "fire"]
    assert [(c[1], c[2]) for c in fires] == [("location_swap:KUMKAPI", Level.WARNING)]
    assert "dedektör profiline karşı" in fires[0][3]
