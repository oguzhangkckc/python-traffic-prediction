"""location_mapping geometri yardımcıları ve aday tablosu (find_nearest_segments.render)."""

from __future__ import annotations

import pytest

from src.scripts.find_nearest_segments import Snapshot, render
from src.services.location_mapping import (
    bearing_deg,
    bearing_diff,
    compass_label,
    distance_to_polyline_m,
    find_candidates,
    haversine_m,
)

P = (41.0, 29.0)
DLAT_100M = 100 / 111_195


def test_haversine_one_degree_latitude():
    assert haversine_m((41.0, 29.0), (42.0, 29.0)) == pytest.approx(111_195, rel=1e-3)


def test_bearing_matches_compass_and_sql_reference():
    assert bearing_deg([(41.0, 29.0), (41.0, 29.01)]) == pytest.approx(90, abs=0.01)
    assert bearing_deg([(41.0, 29.0), (41.01, 29.0)]) == pytest.approx(0, abs=0.01)
    assert bearing_deg([(41.0, 29.0), (40.99, 29.0)]) == pytest.approx(180, abs=0.01)
    assert bearing_deg([(41.0, 29.01), (41.0, 29.0)]) == pytest.approx(270, abs=0.01)
    assert bearing_deg([(41.0, 29.0)]) is None


def test_bearing_diff_wraps_and_compass_labels():
    assert bearing_diff(350, 10) == 20
    assert bearing_diff(10, 350) == 20
    assert bearing_diff(90, 270) == 180
    assert [compass_label(b) for b in (0, 44, 68, 90, 180, 270, 337, 359)] == ["K", "KD", "D", "D", "G", "B", "KB", "K"]


def test_distance_to_polyline_uses_closest_segment_point():
    east_west = [(P[0] + DLAT_100M, 28.99), (P[0] + DLAT_100M, 29.01)]
    assert distance_to_polyline_m(P, east_west) == pytest.approx(100, rel=0.01)
    beyond_end = [(P[0], 29.002), (P[0], 29.01)]
    assert distance_to_polyline_m(P, beyond_end) == pytest.approx(haversine_m(P, (P[0], 29.002)), rel=0.01)


def test_find_candidates_filters_and_sorts():
    segs = [
        (2, [(P[0] + 2 * DLAT_100M, 28.99), (P[0] + 2 * DLAT_100M, 29.01)], "A"),
        (1, [(P[0] + DLAT_100M / 2, 29.01), (P[0] + DLAT_100M / 2, 28.99)], "A"),
        (3, [(P[0] + 3 * DLAT_100M, 28.99), (P[0] + 3 * DLAT_100M, 29.01)], "B"),
    ]
    cands = find_candidates(P, segs, 250)
    assert [c.segment_id for c in cands] == [1, 2]
    assert cands[0].bearing == pytest.approx(270, abs=0.1)
    assert cands[1].distance_m == pytest.approx(200, rel=0.01)


def test_render_groups_shared_coordinates_and_lists_references():
    snap = Snapshot(
        locations=[
            {"code": "X", "lat": P[0], "lon": P[1], "segment_ids": None},
            {"code": "X_DONUS", "lat": P[0], "lon": P[1], "segment_ids": None},
            {"code": "M", "lat": 41.5, "lon": 29.5, "segment_ids": [7]},
        ],
        segments=[
            (5, [(P[0] + DLAT_100M / 2, 28.99), (P[0] + DLAT_100M / 2, 29.01)], "İLÇE"),
            (7, [(41.5, 29.5), (41.51, 29.5)], "BAŞKA"),
        ],
        speeds={5: (42.0, 2)},
        updated_at="2026-12-16T12:00:00+00:00",
    )
    out = render(snap, None, 200)
    assert "| M | 7 | 0.0 | K | BAŞKA | veri yok |" in out
    assert "X / X_DONUS — nokta 41.00000, 29.00000; ±200 m içinde 1 aday" in out
    assert "| 5 | 50 | 90.0 | D | 1678 | İLÇE | 42 (sınıf 2) |" in out
    assert "M —" not in out
