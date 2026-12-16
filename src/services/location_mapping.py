"""Lokasyon ↔ TKM segment eşlemesi için saf geometri yardımcıları (DB'ye gitmez).

Koordinatlar (lat, lon) sırasıyla verilir; DB'deki segment_geometry.coordinates de [[lat, lon], ...].
Yön açısı location_alignment.bearing_statement() ile aynı tanımdadır: ilk → son nokta, pusula
derecesi (0 = kuzey, 90 = doğu).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

EARTH_RADIUS_M = 6_371_000.0
DEFAULT_MAX_DISTANCE_M = 200.0

Point = tuple[float, float]


def haversine_m(a: Point, b: Point) -> float:
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(h))


def bearing_deg(coords: Sequence[Point]) -> float | None:
    if len(coords) < 2:
        return None
    lat1, lon1 = map(math.radians, coords[0])
    lat2, lon2 = map(math.radians, coords[-1])
    x = math.sin(lon2 - lon1) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(lon2 - lon1)
    return math.degrees(math.atan2(x, y)) % 360


def bearing_diff(a: float, b: float) -> float:
    """İki pusula açısı arasındaki en küçük fark (0–180)."""
    d = abs(a - b) % 360
    return 360 - d if d > 180 else d


def compass_label(bearing: float) -> str:
    labels = ("K", "KD", "D", "GD", "G", "GB", "B", "KB")
    return labels[int(((bearing % 360) + 22.5) // 45) % 8]


def length_m(coords: Sequence[Point]) -> float:
    return sum(haversine_m(coords[i], coords[i + 1]) for i in range(len(coords) - 1))


def distance_to_polyline_m(p: Point, coords: Sequence[Point]) -> float:
    """Noktanın çoklu çizgiye en kısa uzaklığı. 200 m ölçeğinde yerel eşdikdörtgen izdüşüm yeterli."""
    if not coords:
        return math.inf
    k = math.cos(math.radians(p[0]))

    def xy(q: Point) -> tuple[float, float]:
        return (math.radians(q[1] - p[1]) * k * EARTH_RADIUS_M, math.radians(q[0] - p[0]) * EARTH_RADIUS_M)

    pts = [xy(q) for q in coords]
    if len(pts) == 1:
        return math.hypot(*pts[0])
    best = math.inf
    for (x1, y1), (x2, y2) in zip(pts, pts[1:], strict=False):
        dx, dy = x2 - x1, y2 - y1
        seg2 = dx * dx + dy * dy
        t = 0.0 if seg2 == 0 else max(0.0, min(1.0, -(x1 * dx + y1 * dy) / seg2))
        best = min(best, math.hypot(x1 + t * dx, y1 + t * dy))
    return best


@dataclass(frozen=True)
class Candidate:
    segment_id: int
    distance_m: float
    bearing: float | None
    length_m: float
    district: str | None


def find_candidates(
    p: Point,
    segments: Iterable[tuple[int, Sequence[Point], str | None]],
    max_distance_m: float = DEFAULT_MAX_DISTANCE_M,
) -> list[Candidate]:
    """segments: (segment_id, [(lat, lon), ...], ilçe). Uzaklığa göre sıralı adaylar."""
    out = []
    for seg_id, coords, district in segments:
        d = distance_to_polyline_m(p, coords)
        if d <= max_distance_m:
            out.append(Candidate(seg_id, d, bearing_deg(coords), length_m(coords), district))
    return sorted(out, key=lambda c: (c.distance_m, c.segment_id))
