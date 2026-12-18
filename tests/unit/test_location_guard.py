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
