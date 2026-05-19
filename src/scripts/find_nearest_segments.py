"""
Her aktif traffic_locations satırı için segment_geometry tablosundaki en yakın
segment_id'yi bulur ve LOCATION_SEGMENT_MAP formatında basar.

Çıktıyı doğrudan src/api/v1/routes/traffic.py içine kopyalayabilirsin.

Kullanım:
    python -m src.scripts.find_nearest_segments
    python -m src.scripts.find_nearest_segments --max-distance-km 0.5
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import sys
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.infrastructure.database.connection import engine

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """İki nokta arası küresel mesafe (km)."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlon / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def midpoint(coords: list) -> tuple[float, float] | None:
    """coordinates: [[lat, lon], ...] - segmentin orta noktasını döner."""
    if not coords:
        return None
    pts = [c for c in coords if isinstance(c, (list, tuple)) and len(c) >= 2]
    if not pts:
        return None
    lat = sum(p[0] for p in pts) / len(pts)
    lon = sum(p[1] for p in pts) / len(pts)
    return lat, lon


async def find_nearest(max_distance_km: float | None) -> None:
    async with engine.begin() as conn:
        # Aktif lokasyonları çek
        locations = (
            await conn.execute(
                text("SELECT code, name, lat, lon FROM traffic_locations WHERE is_active ORDER BY id")
            )
        ).all()

        # Tüm segment geometrilerini bir kerede yükle (12K satır × birkaç koordinat → bellek dostu)
        segments = (
            await conn.execute(text("SELECT segment_id, coordinates FROM segment_geometry"))
        ).all()

    logger.info(f"{len(locations)} lokasyon, {len(segments)} segment yüklendi.")

    # Segment orta noktalarını hesapla
    segment_centroids: list[tuple[int, float, float]] = []
    for seg_id, coords in segments:
        mp = midpoint(coords or [])
        if mp:
            segment_centroids.append((seg_id, mp[0], mp[1]))

    logger.info(f"{len(segment_centroids)} segment için orta nokta hesaplandı.")
    print()
    print("# ─── Önerilen LOCATION_SEGMENT_MAP ─────────────────────────────────────")
    print("LOCATION_SEGMENT_MAP: dict[str, int] = {")

    for loc in locations:
        code, name, lat, lon = loc.code, loc.name, loc.lat, loc.lon

        best_id = None
        best_dist = float("inf")
        for seg_id, slat, slon in segment_centroids:
            d = haversine_km(lat, lon, slat, slon)
            if d < best_dist:
                best_dist = d
                best_id = seg_id

        warn = ""
        if max_distance_km is not None and best_dist > max_distance_km:
            warn = f"  # ⚠ {best_dist*1000:.0f}m uzak — kontrol et"
        elif best_dist > 0.3:
            warn = f"  # ⚠ {best_dist*1000:.0f}m — kontrol et"

        comment = f"  # {name} (~{best_dist*1000:.0f}m){warn[1:] if warn.startswith('  #') else warn}"
        print(f'    "{code}": {best_id},{comment}')

    print("}")
    await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Lokasyon → en yakın segment_id eşleştirici")
    parser.add_argument(
        "--max-distance-km",
        type=float,
        default=None,
        help="Bundan uzak eşleşmeler ⚠ ile işaretlenir (varsayılan: işaretsiz).",
    )
    args = parser.parse_args()
    asyncio.run(find_nearest(args.max_distance_km))


if __name__ == "__main__":
    main()
