"""Saatlik lokasyon ölçümü: bin → saat özeti, eksik saat tespiti, kaynak sıralı backfill (DB yok)."""

from __future__ import annotations

from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from src.core.entities.models import location_direction
from src.services import location_measurements as lm
from src.services.location_measurements import HourlySpeed, MappedLocation

UTC = timezone.utc
LOCS = [
    MappedLocation(1, "FSM_AVRUPA", (472,)),
    MappedLocation(2, "FSM_AVRUPA_DONUS", (10472, 10473)),
]


def bins(rows) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["bin_start", "segment_id", "speed_kmh"]).assign(
        bin_start=lambda d: pd.to_datetime(d["bin_start"], utc=True)
    )


def test_direction_labels_match_seed_registry():
    from src.scripts.seed_data import LOCATION_REGISTRY

    for code, (_csv, direction) in LOCATION_REGISTRY.items():
        assert location_direction(code).value == direction, code


def test_density_index_is_clamped():
    assert lm.density_index(0) == 1.0
    assert lm.density_index(60) == 0.5
    assert lm.density_index(150) == 0.0


def test_hourly_from_bins_two_level_mean_and_min_bins():
    df = bins([
        # lokasyon 2, 10:00 saati: bin başına iki segmentin ortalaması, sonra bin'lerin ortalaması
        ("2026-12-16T10:00Z", 10472, 40.0), ("2026-12-16T10:00Z", 10473, 60.0),   # bin = 50
        ("2026-12-16T10:15Z", 10472, 70.0),                                         # bin = 70
        ("2026-12-16T10:30Z", 10473, np.nan),                                       # geçersiz bin
        # lokasyon 1, 10:00 saati: tek geçerli bin → yazılmaz
        ("2026-12-16T10:45Z", 472, 80.0),
        # lokasyon 1, 11:00 saati
        ("2026-12-16T11:00Z", 472, 30.0), ("2026-12-16T11:15Z", 472, 50.0), ("2026-12-16T11:30Z", 472, 70.0),
        # eşlemesiz segment yok sayılır
        ("2026-12-16T11:00Z", 999, 5.0),
    ])
    rows = {(r.location_id, r.hour): r for r in lm.hourly_from_bins(df, LOCS)}
    h10, h11 = datetime(2026, 12, 16, 10, tzinfo=UTC), datetime(2026, 12, 16, 11, tzinfo=UTC)
    assert set(rows) == {(2, h10), (1, h11)}
    assert rows[(2, h10)].speed == pytest.approx(60.0) and rows[(2, h10)].n_bins == 2
    assert rows[(1, h11)].speed == pytest.approx(50.0) and rows[(1, h11)].n_bins == 3


def test_hourly_from_bins_empty_inputs():
    assert lm.hourly_from_bins(bins([]), LOCS) == []
    assert lm.hourly_from_bins(bins([("2026-12-16T10:00Z", 472, 50.0)]), []) == []


# ── Bellek içi sahte DB ──────────────────────────────────────────────────────

class _Result:
    def __init__(self, rows) -> None:
        self._rows = rows

    def all(self):
        return self._rows


class _Row:
    def __init__(self, **kw) -> None:
        self.__dict__.update(kw)


class FakeDB:
    """location_measurements'ın çalıştırdığı 4 sorgunun bellek içi karşılığı."""

    def __init__(self, locations, bins_15m: pd.DataFrame) -> None:
        self.locations = locations
        self.bins_15m = bins_15m
        self.measurements: dict[tuple[int, datetime], dict] = {}
        self.queried_15m: list[tuple[datetime, datetime]] = []

    def factory(self):
        return FakeSession(self)


class FakeSession:
    def __init__(self, db: FakeDB) -> None:
        self.db = db

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def commit(self):
        return None

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        db = self.db
        if "FROM traffic_locations" in sql:
            return _Result([_Row(id=loc.id, code=loc.code, segment_ids=list(loc.segment_ids)) for loc in db.locations])
        if "average_speed, source" in sql:
            return _Result([
                _Row(location_id=loc_id, time=t, average_speed=row["speed"], source=row["source"])
                for (loc_id, t), row in db.measurements.items()
                if loc_id in params["ids"] and params["lo"] <= t < params["hi"]
            ])
        if "SELECT location_id, time" in sql:
            return _Result([
                _Row(location_id=loc_id, time=t) for (loc_id, t) in db.measurements
                if loc_id in params["ids"] and params["lo"] <= t < params["hi"]
            ])
        if "FROM segment_traffic_15m" in sql:
            db.queried_15m.append((params["lo"], params["hi"]))
            df = db.bins_15m
            df = df[(df["bin_start"] >= params["lo"]) & (df["bin_start"] < params["hi"])]
            return _Result([
                _Row(location_id=r.location_id, hour=r.hour, speed=r.speed, n_bins=r.n_bins)
                for r in lm.hourly_from_bins(df, db.locations)
            ])
        if "INSERT INTO traffic_measurements" in sql:
            for p in params:
                key = (p["location_id"], p["time"])
                if db.measurements.get(key, p).get("source", p["source"]) != p["source"]:
                    continue  # ON CONFLICT ... WHERE source = EXCLUDED.source
                db.measurements[key] = p
            return _Result([])
        raise AssertionError(f"beklenmeyen sorgu: {sql[:80]}")


class FakeStore:
    def __init__(self, days: dict[date, pd.DataFrame] | None = None) -> None:
        self.days = days or {}
        self.reads: list[date] = []

    def has_day(self, day: date) -> bool:
        return day in self.days

    def read_range(self, start, end, segment_ids=None):
        self.reads.append(start.date())
        df = self.days[start.date()]
        if segment_ids is not None:
            df = df[df["segment_id"].isin(segment_ids)]
        return df


class FakeB2:
    def __init__(self, store: FakeStore, archive: dict[date, pd.DataFrame], allowed: bool = True) -> None:
        self.store = store
        self.archive = archive
        self.allowed = allowed
        self.fetched: list[date] = []
        self.asked: list[tuple[date, set[int]]] = []

    async def can_fetch(self, day: date, hours: set[int]) -> bool:
        self.asked.append((day, hours))
        return self.allowed

    async def fetch(self, day: date) -> None:
        self.fetched.append(day)
        if day in self.archive:
            self.store.days[day] = self.archive[day]


def full_hours(day: date, hours, segs, speed=50.0) -> pd.DataFrame:
    rows = []
    for h in hours:
        for q in range(4):
            t = datetime(day.year, day.month, day.day, h, 15 * q, tzinfo=UTC)
            rows.extend((t, s, speed) for s in segs)
    return bins(rows)


async def test_find_missing_hours_groups_by_day():
    db = FakeDB(LOCS[:1], bins([]))
    db.measurements[(1, datetime(2026, 12, 15, 23, tzinfo=UTC))] = {}
    async with db.factory() as session:
        missing = await lm.find_missing_hours(
            session, LOCS[:1], datetime(2026, 12, 15, 22, tzinfo=UTC), datetime(2026, 12, 16, 2, tzinfo=UTC),
        )
    assert {d: sorted(h.hour for _, h in v) for d, v in missing.items()} == {
        date(2026, 12, 15): [22], date(2026, 12, 16): [0, 1],
    }


async def test_materialize_range_upserts_with_direction_and_source():
    db = FakeDB(LOCS, full_hours(date(2026, 12, 16), [9, 10], [472, 10472, 10473], speed=60.0))
    lo, hi = datetime(2026, 12, 16, 9, tzinfo=UTC), datetime(2026, 12, 16, 11, tzinfo=UTC)
    assert await lm.materialize_range(db.factory, lo, hi) == 4
    row = db.measurements[(2, datetime(2026, 12, 16, 10, tzinfo=UTC))]
    assert row["direction"] == "anadolu_to_avrupa" and row["source"] == "tkm_segment"
    assert row["speed"] == 60.0 and row["density"] == 0.5


async def test_backfill_uses_sources_in_order_and_one_b2_day_per_run():
    d1, d2, d3 = date(2026, 12, 13), date(2026, 12, 14), date(2026, 12, 15)
    segs = [472]
    db = FakeDB(LOCS[:1], full_hours(d3, range(24), segs))          # d3 tamamen 15m'de
    store = FakeStore({d2: full_hours(d2, range(12), segs)})        # d2'nin yarısı depoda
    archive = {d1: full_hours(d1, range(24), segs), d2: full_hours(d2, range(24), segs)}
    b2 = FakeB2(store, archive)
    lo, hi = datetime(2026, 12, 13, tzinfo=UTC), datetime(2026, 12, 16, tzinfo=UTC)

    report = await lm.backfill_missing(db.factory, lo, hi, store, b2, b2_budget=1)
    assert report.missing_before == 72
    assert report.filled == {"segment_traffic_15m": 24, "bin_store": 12, "local_archive": 0, "b2": 12}
    assert b2.fetched == [d2]                       # en yeni eksik gün önce, tek B2 günü
    assert b2.asked == [(d2, set(range(12, 24)))]   # fetcher yalnız hâlâ eksik saatleri görür
    assert report.missing_after == 24               # d1 bir sonraki çalıştırmaya kaldı

    report = await lm.backfill_missing(db.factory, lo, hi, store, b2, b2_budget=1)
    assert report.filled["b2"] == 24 and b2.fetched == [d2, d1]
    assert report.missing_after == 0

    report = await lm.backfill_missing(db.factory, lo, hi, store, b2, b2_budget=1)
    assert report.missing_before == 0 and b2.fetched == [d2, d1]   # idempotent, kaynaklara gitmez
    assert len(db.measurements) == 72


async def test_backfill_skips_b2_when_not_allowed_and_queries_only_missing_window():
    day = date(2026, 12, 15)
    db = FakeDB(LOCS[:1], bins([]))
    for h in range(24):
        if h not in (5, 6):
            db.measurements[(1, datetime(2026, 12, 15, h, tzinfo=UTC))] = {}
    store = FakeStore()
    b2 = FakeB2(store, {day: full_hours(day, range(24), [472])}, allowed=False)
    report = await lm.backfill_missing(
        db.factory, datetime(2026, 12, 15, tzinfo=UTC), datetime(2026, 12, 16, tzinfo=UTC), store, b2,
    )
    assert report.missing_after == 2 and b2.fetched == []
    assert db.queried_15m == [(datetime(2026, 12, 15, 5, tzinfo=UTC), datetime(2026, 12, 15, 7, tzinfo=UTC))]


async def test_backfill_without_mapped_locations_is_noop():
    db = FakeDB([], bins([]))
    report = await lm.backfill_missing(
        db.factory, datetime(2026, 12, 15, tzinfo=UTC), datetime(2026, 12, 16, tzinfo=UTC), FakeStore(),
    )
    assert report.as_dict() == {
        "missing_before": 0, "missing_after": 0,
        "filled": {"segment_traffic_15m": 0, "bin_store": 0, "local_archive": 0, "b2": 0},
        "local_days": [], "b2_days": [],
    }


async def test_backfill_tries_local_archive_before_b2_within_budget():
    d1, d2, d3 = date(2026, 12, 13), date(2026, 12, 14), date(2026, 12, 15)
    segs = [472]
    db = FakeDB(LOCS[:1], bins([]))
    store = FakeStore()
    local = FakeB2(store, {d3: full_hours(d3, range(24), segs), d2: full_hours(d2, range(20), segs)})
    b2 = FakeB2(store, {d2: full_hours(d2, range(24), segs), d1: full_hours(d1, range(24), segs)})
    lo, hi = datetime(2026, 12, 13, tzinfo=UTC), datetime(2026, 12, 16, tzinfo=UTC)

    report = await lm.backfill_missing(db.factory, lo, hi, store, b2, b2_budget=1, local=local, local_budget=2)
    assert local.fetched == [d3, d2]                # en yeni gün önce, yerel bütçe 2 gün
    assert b2.fetched == [d2]                       # yerelde eksik kalan 4 saat B2'den
    assert report.filled == {"segment_traffic_15m": 0, "bin_store": 0, "local_archive": 44, "b2": 4}
    assert report.local_days == ["2026-12-15", "2026-12-14"] and report.b2_days == ["2026-12-14"]
    assert report.missing_after == 24               # d1: yerel bütçe ve B2 bütçesi doldu


async def test_store_rows_read_only_mapped_segments():
    day = date(2026, 12, 15)
    store = FakeStore({day: full_hours(day, [3], [472, 999])})
    rows = await lm._rows_from_store(store, day, LOCS[:1])
    assert rows == [HourlySpeed(1, datetime(2026, 12, 15, 3, tzinfo=UTC), 50.0, 4)]
    assert store.reads == [day]


def test_source_diff_table_uses_local_hour_keys():
    from src.scripts.source_diff_report import build_table

    df = pd.DataFrame({
        "code": ["FSM_AVRUPA"] * 3,
        "segment_ids": [[472]] * 3,
        "time": pd.to_datetime(["2026-12-16T05:00Z", "2026-12-16T06:00Z", "2026-12-16T07:00Z"]),
        "speed": [60.0, 50.0, 40.0],
    })
    # 05:00Z = 08:00 yerel, Çarşamba (2)
    seasonal = {(8, 2): 70.0, (9, 2): 60.0, (10, 2): 50.0}
    [row] = build_table(df, lambda code: (seasonal, 99.0))
    assert row["segments"] == "472" and row["hours"] == 3
    assert row["mean_diff"] == pytest.approx(-10.0) and row["mae"] == pytest.approx(10.0)
    assert row["corr"] == pytest.approx(1.0)


def _seed(db, loc_id: int, t: datetime, speed: float, source: str = "tkm_segment") -> None:
    db.measurements[(loc_id, t)] = {"time": t, "location_id": loc_id, "speed": speed, "source": source}


async def test_recompute_history_uses_current_mapping_and_is_idempotent():
    d0, d1 = date(2026, 12, 14), date(2026, 12, 15)
    loc = MappedLocation(3, "D100_15TEMMUZ_AVRUPA", (442, 443))
    db = FakeDB([loc], full_hours(d1, [8, 9], [442, 443], speed=70.0))          # d1: 15m'de 2 saat
    store = FakeStore({d0: full_hours(d0, [8], [442, 443], speed=40.0),
                       d1: full_hours(d1, [8, 10], [442, 443], speed=10.0)})   # d1 08 15m'den gelir
    t = lambda d, h: datetime(d.year, d.month, d.day, h, tzinfo=UTC)          # noqa: E731
    _seed(db, 3, t(d0, 8), 33.0)                       # eski eşlemeden
    _seed(db, 3, t(d1, 9), 70.0)                       # zaten doğru
    _seed(db, 3, t(d1, 11), 55.0)                      # yeni segmentlerde karşılığı yok
    _seed(db, 3, t(d1, 10), 99.0, source="csv_seed")   # seed: dokunulmaz
    lo, hi = t(d0, 0), t(d1, 0) + (t(d1, 0) - t(d0, 0))

    dry = await lm.recompute_history(db.factory, store, ["D100_15TEMMUZ_AVRUPA"], lo, hi, dry_run=True)
    assert db.measurements[(3, t(d0, 8))]["speed"] == 33.0
    assert (dry.changed, dry.unchanged, dry.added) == (1, 1, 1)

    report = await lm.recompute_history(db.factory, store, ["D100_15TEMMUZ_AVRUPA"], lo, hi)
    assert report.written == {"segment_traffic_15m": 2, "bin_store": 1} and report.days == 2   # d1 10 seed
    assert (3, t(d1, 10)) not in report.values
    assert report.values[(3, t(d0, 8))] == (33.0, 40.0)
    assert report.values[(3, t(d1, 8))] == (None, 70.0)
    assert report.not_recomputed == [(3, t(d1, 11))]
    assert db.measurements[(3, t(d0, 8))]["speed"] == 40.0
    assert db.measurements[(3, t(d1, 11))]["speed"] == 55.0
    assert db.measurements[(3, t(d1, 10))]["source"] == "csv_seed"
    assert report.as_dict()["max_abs_delta_kmh"] == 7.0

    again = await lm.recompute_history(db.factory, store, ["D100_15TEMMUZ_AVRUPA"], lo, hi)
    assert (again.changed, again.added, again.unchanged) == (0, 0, 3)
    assert db.measurements[(3, t(d1, 10))]["speed"] == 99.0


async def test_recompute_history_rejects_unmapped_codes():
    db = FakeDB(LOCS, bins([]))
    with pytest.raises(ValueError, match="KUMKAPI"):
        await lm.recompute_history(
            db.factory, None, ["FSM_AVRUPA", "KUMKAPI"],
            datetime(2026, 12, 15, tzinfo=UTC), datetime(2026, 12, 16, tzinfo=UTC),
        )


def test_recompute_day_table_shows_local_hours():
    from src.scripts.recompute_location_history import day_table

    report = lm.RecomputeReport()
    report.values[(3, datetime(2026, 12, 9, 21, tzinfo=UTC))] = (75.8, 80.8)      # 10.12 00:00 TR
    lines = day_table(report, {3: "D100_15TEMMUZ_AVRUPA"}, date(2026, 12, 10))
    assert lines[0] == "saat (TR) | D100_15TEMMUZ_AVRUPA eski → yeni"
    assert lines[1] == "00 | 75.8 → 80.8" and lines[2] == "01 | - → -" and len(lines) == 25
