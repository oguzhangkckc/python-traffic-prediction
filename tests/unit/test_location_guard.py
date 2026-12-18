"""location_guard: eşleme kaybında aday seçimi (±45°, ≤ 200 m, canlı) ve yön takası şüphesi."""

from __future__ import annotations

from src.services.location_guard import (
    SWAP_MIN_HOURS,
    LocationMapping,
    lost_segments,
    pick_replacement,
    plan_remap,
    swap_check,
)
from src.services.location_mapping import Candidate


def _m(segment_ids=(442, 443), bearing=128.5):
    return LocationMapping(3, "D100_15TEMMUZ_AVRUPA", 41.0, 29.0, tuple(segment_ids), bearing)


def _c(seg, dist, bearing):
    return Candidate(seg, dist, bearing, 300.0, "Üsküdar")


def test_lost_segments_missing_from_geometry_or_silent():
    m = _m()
    assert lost_segments(m, {442, 443}, {442, 443}) == ()
    assert lost_segments(m, {443}, {442, 443}) == (442,)
    assert lost_segments(m, {442, 443}, {442}) == (443,)


def test_pick_replacement_rules():
    m = _m()
    live = {1, 2, 3, 4, 5, 6}
    cands = [
        _c(1, 20.0, 310.0),   # ters yön
        _c(2, 30.0, None),    # açısız
        _c(3, 40.0, 170.0),   # 41.5° fark: sınır içinde
        _c(4, 35.0, 120.0),   # canlı değil
        _c(5, 250.0, 128.0),  # 200 m dışında
    ]
    assert pick_replacement(m, cands, live - {4}, taken=set()).segment_id == 3
    assert pick_replacement(m, cands, live, taken=set()).segment_id == 4
    assert pick_replacement(m, cands, live, taken={3, 4}) is None
    assert pick_replacement(_m(bearing=None), cands, live, taken=set()) is None


def test_plan_remap_replaces_only_lost_and_never_reuses():
    m = _m()
    cands = [_c(443, 5.0, 130.0), _c(900, 15.0, 125.0), _c(901, 25.0, 140.0)]
    plan = plan_remap(m, (442,), cands, live={443, 900, 901})
    assert plan.new_ids == (900, 443)
    assert "442 → 900" in plan.describe()

    both = plan_remap(m, (442, 443), cands, live={900, 901})
    assert both.new_ids == (900, 901)


def test_plan_remap_all_or_nothing():
    m = _m()
    plan = plan_remap(m, (442, 443), [_c(900, 15.0, 125.0)], live={900})
    assert plan.new_ids is None and plan.replacements == {}
    assert "Eşleme silinmedi" in plan.describe()


def _rows(n, swapped):
    # gidiş akşam yavaş (30), dönüş hızlı (70); takaslıysa ölçümler ters yönden gelir
    pf, pb = 30.0, 70.0
    af, ab = (70.0, 30.0) if swapped else (32.0, 68.0)
    return [(pf, pb, af, ab)] * n


def test_swap_check_flags_only_when_both_directions_fit_better_swapped():
    ok = swap_check("D100_KARTAL", "D100_KARTAL_DONUS", _rows(SWAP_MIN_HOURS, swapped=False))
    assert ok.enough and not ok.suspect
    assert ok.mae_direct == (2.0, 2.0) and ok.mae_swapped == (38.0, 38.0)

    bad = swap_check("D100_KARTAL", "D100_KARTAL_DONUS", _rows(SWAP_MIN_HOURS, swapped=True))
    assert bad.suspect
    assert "takaslı 0.0" in bad.describe()
    assert bad.as_dict()["suspect"] is True

    one_side = swap_check("KUMKAPI", "KUMKAPI_DONUS", [(30.0, 40.0, 60.0, 40.0)] * SWAP_MIN_HOURS)
    assert one_side.mae_direct == (30.0, 0.0) and one_side.mae_swapped == (10.0, 20.0)
    assert not one_side.suspect


def test_swap_check_needs_enough_hours():
    few = swap_check("KUMKAPI", "KUMKAPI_DONUS", _rows(SWAP_MIN_HOURS - 1, swapped=True))
    assert not few.enough and not few.suspect
    empty = swap_check("KUMKAPI", "KUMKAPI_DONUS", [])
    assert empty.n == 0 and not empty.suspect
    assert "eşleşen saat yok" in empty.describe()
    assert empty.as_dict()["mae_direct"] is None


# ── guard_mappings: kapsama kapısı ve toplu sınır (sahte DB) ──────────────────

import math  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from src.infrastructure.notify import Level  # noqa: E402
from src.services import location_worker as lw  # noqa: E402

GUARD_NOW = datetime(2026, 12, 18, 5, tzinfo=timezone.utc)


def _line(lat, lon, bearing, half_m=60.0):
    dy = half_m * math.cos(math.radians(bearing)) / 111_320
    dx = half_m * math.sin(math.radians(bearing)) / (111_320 * math.cos(math.radians(lat)))
    return [[lat - dy, lon - dx], [lat + dy, lon + dx]]


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)

    def one(self):
        (row,) = self._rows
        return row


class _GuardDB:
    """guard_mappings'in SQL'lerini (location_worker sabitleri) birebir tanıyan sahte DB."""

    def __init__(self, n_locations=12, broken=(), n_live=12_500, n_geometry=13_000):
        self.locations = [
            SimpleNamespace(id=i + 1, code=f"LOC{i + 1}", lat=41.0 + 0.02 * i, lon=29.0, segment_ids=[100 + i],
                            segment_bearing=90.0)
            for i in range(n_locations)
        ]
        self.geometry = {loc.segment_ids[0]: _line(loc.lat, loc.lon, 90.0) for loc in self.locations}
        self.live = set(self.geometry)
        for i in broken:                                   # kırık: segment geometriden düştü, aday var
            loc = self.locations[i]
            del self.geometry[loc.segment_ids[0]]
            self.live.discard(loc.segment_ids[0])
            self.geometry[900 + i] = _line(loc.lat, loc.lon, 95.0)
            self.live.add(900 + i)
        self.coverage = (n_live, n_geometry)
        self.updates: list[dict] = []

    def factory(self):
        return _GuardSession(self)


class _GuardSession:
    def __init__(self, db: _GuardDB) -> None:
        self.db = db

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def commit(self):
        pass

    async def execute(self, stmt, params=None):
        sql, db = str(stmt), self.db
        if sql == lw._COVERAGE_SQL:
            return _Result([db.coverage])
        if sql == lw._GUARD_LOCATIONS_SQL:
            return _Result(db.locations)
        if sql == lw._GEOMETRY_IDS_SQL:
            return _Result([(i,) for i in params["ids"] if i in db.geometry])
        if sql == lw._LIVE_IDS_SQL:
            return _Result([(i,) for i in params["ids"] if i in db.live])
        if sql == lw._ALL_GEOMETRY_SQL:
            return _Result([SimpleNamespace(segment_id=i, coordinates=c, district=None)
                            for i, c in db.geometry.items()])
        if sql == lw._REMAP_SQL:
            db.updates.append(params)
            return SimpleNamespace(rowcount=1)
        raise AssertionError(f"beklenmeyen SQL: {sql}")


class _Alerts:
    def __init__(self):
        self.calls = []

    async def fire(self, key, level, title, detail):
        self.calls.append(("fire", key, level, detail))

    async def resolve(self, key):
        self.calls.append(("resolve", key))

    async def notify_event(self, level, title, detail):
        self.calls.append(("event", title, level, detail))


async def _guard(db, alerts):
    return await lw.guard_mappings(db.factory, alerts, GUARD_NOW, min_coverage=0.80, max_remaps=3)


async def test_guard_skips_on_low_coverage_without_writing_or_resolving():
    db = _GuardDB(broken=(0, 1), n_live=6_500, n_geometry=13_000)
    alerts = _Alerts()
    out = await _guard(db, alerts)
    assert out == {"skipped": "kapsama %50", "coverage": 0.5}
    assert db.updates == [] and alerts.calls == []


async def test_guard_bulk_breakage_changes_nothing_and_fires_one_critical():
    db = _GuardDB(broken=(0, 1, 2, 3))           # 4 > 3; hepsinin adayı var
    alerts = _Alerts()
    out = await _guard(db, alerts)
    assert db.updates == []
    assert out["bulk"] == ["LOC1", "LOC2", "LOC3", "LOC4"] and out["remapped"] == []
    fires = [c for c in alerts.calls if c[0] == "fire"]
    assert [(c[1], c[2]) for c in fires] == [(lw.BULK_ALERT_KEY, Level.CRITICAL)]
    assert "4 lokasyon aynı anda kayıp" in fires[0][3] and "LOC4 [103]" in fires[0][3]
    assert not [c for c in alerts.calls if c[0] == "event"]
    resolved = {c[1] for c in alerts.calls if c[0] == "resolve"}
    assert resolved == {f"location_mapping:LOC{i}" for i in range(5, 13)}   # yalnız sağlamlar


async def test_guard_at_limit_remaps_and_resolves_bulk_key():
    db = _GuardDB(broken=(0, 1, 2))              # sınırda: 3 lokasyon tek tek yeniden eşlenir
    alerts = _Alerts()
    out = await _guard(db, alerts)
    assert [r["new"] for r in out["remapped"]] == [[900], [901], [902]]
    assert len(db.updates) == 3
    assert ("resolve", lw.BULK_ALERT_KEY) in alerts.calls
    assert not [c for c in alerts.calls if c[0] == "fire"]


async def test_guard_single_remap_warning_points_to_recompute():
    db = _GuardDB(broken=(4,))
    alerts = _Alerts()
    out = await _guard(db, alerts)
    assert out["remapped"] == [{"code": "LOC5", "old": [104], "new": [904]}] and out["coverage"] == 0.962
    assert db.updates == [{"id": 5, "new": [904], "old": [104]}]
    (event,) = [c for c in alerts.calls if c[0] == "event"]
    assert event[2] is Level.WARNING
    assert "104 → 904" in event[3]
    assert "Geçmiş saatler eski segmentle kaldı" in event[3]
    assert "recompute_location_history --codes LOC5 --dry-run" in event[3]
