"""Lokasyonlar için ±N m içindeki aday TKM segmentlerini tablo olarak basar (salt okunur).

Her aday: segment_id, lokasyona en kısa uzaklık (m), yön açısı (° ve pusula), uzunluk, ilçe,
son anlık görüntüdeki hız. Aynı koordinatı paylaşan lokasyonlar (gidiş/dönüş) tek tabloda.
Eşlemesi olan lokasyonlar referans olarak (segment ve açısıyla) listelenir.

Kaynak ya DB'dir (varsayılan) ya da sitenin herkese açık uçları (--api); --api prod DB'ye
bağlanmadan aday tablosu üretmek içindir.

Kullanım:
    python -m src.scripts.find_nearest_segments
    python -m src.scripts.find_nearest_segments --api https://traffic.oguzhangokcekoca.com/api/v1
    python -m src.scripts.find_nearest_segments --codes KUMKAPI,KUMKAPI_DONUS --max-distance-m 150
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, field

from src.services.location_mapping import DEFAULT_MAX_DISTANCE_M, bearing_deg, compass_label, find_candidates


@dataclass
class Snapshot:
    locations: list[dict]
    segments: list[tuple[int, list[tuple[float, float]], str | None]]
    speeds: dict[int, tuple[float | None, int | None]] = field(default_factory=dict)
    updated_at: str | None = None


def load_from_api(base_url: str) -> Snapshot:
    import httpx

    with httpx.Client(base_url=base_url.rstrip("/"), timeout=60, headers={"User-Agent": "find-nearest-segments"}) as c:
        locations = c.get("/locations").raise_for_status().json()
        geo = c.get("/segments/geometry").raise_for_status().json()["segments"]
        traffic = c.get("/segments/traffic").raise_for_status().json()
    segments = [(sid, [(pt[1], pt[0]) for pt in pts], district) for sid, district, pts in geo]
    speeds = {s["segment_id"]: (s["speed_kmh"], s["congestion_class"]) for s in traffic["segments"]}
    return Snapshot(locations, segments, speeds, traffic.get("updated_at"))


async def load_from_db() -> Snapshot:
    from sqlalchemy import text

    from src.infrastructure.database.connection import engine

    try:
        async with engine.connect() as conn:
            locs = (await conn.execute(text(
                "SELECT code, lat, lon, segment_ids FROM traffic_locations WHERE is_active ORDER BY id"
            ))).mappings().all()
            geo = (await conn.execute(text("SELECT segment_id, coordinates, district FROM segment_geometry"))).all()
            latest = await conn.scalar(text("SELECT max(collected_at) FROM segment_traffic"))
            rows = (await conn.execute(text(
                "SELECT segment_id, speed_kmh, congestion_class FROM segment_traffic WHERE collected_at = :ts"
            ), {"ts": latest})).all() if latest else []
    finally:
        await engine.dispose()
    segments = [(sid, [(pt[0], pt[1]) for pt in coords or [] if pt and len(pt) >= 2], district)
                for sid, coords, district in geo]
    return Snapshot([dict(r) for r in locs], segments, {r[0]: (r[1], r[2]) for r in rows},
                    latest.isoformat() if latest else None)


def _fmt_speed(v: tuple[float | None, int | None] | None) -> str:
    if not v or v[0] is None:
        return "veri yok"
    return f"{v[0]:.0f} (sınıf {v[1]})" if v[1] is not None else f"{v[0]:.0f}"


def render(snap: Snapshot, codes: set[str] | None, max_distance_m: float) -> str:
    by_id = {sid: (coords, district) for sid, coords, district in snap.segments}
    lines = [f"Hız anlık görüntüsü: {snap.updated_at or '-'}", "", "Referans (eşlemesi olan lokasyonlar):", ""]
    lines += ["| lokasyon | segment | açı (°) | yön | ilçe | hız |", "|---|---|---|---|---|---|"]
    for loc in snap.locations:
        for sid in loc.get("segment_ids") or ([loc["segment_id"]] if loc.get("segment_id") else []):
            coords, district = by_id.get(sid, ([], None))
            b = bearing_deg(coords)
            lines.append(f"| {loc['code']} | {sid} | {b:.1f} | {compass_label(b)} | {district or '-'} | "
                         f"{_fmt_speed(snap.speeds.get(sid))} |" if b is not None else f"| {loc['code']} | {sid} | - | - | - | - |")

    groups: dict[tuple[float, float], list[str]] = {}
    for loc in snap.locations:
        mapped = loc.get("segment_ids") or loc.get("segment_id")
        if (codes and loc["code"] not in codes) or (not codes and mapped):
            continue
        groups.setdefault((round(loc["lat"], 6), round(loc["lon"], 6)), []).append(loc["code"])

    for (lat, lon), group_codes in groups.items():
        cands = find_candidates((lat, lon), snap.segments, max_distance_m)
        lines += ["", f"{' / '.join(group_codes)} — nokta {lat:.5f}, {lon:.5f}; ±{max_distance_m:.0f} m içinde "
                      f"{len(cands)} aday", ""]
        lines += ["| segment | uzaklık (m) | açı (°) | yön | uzunluk (m) | ilçe | hız |", "|---|---|---|---|---|---|---|"]
        for c in cands:
            b = f"{c.bearing:.1f} | {compass_label(c.bearing)}" if c.bearing is not None else "- | -"
            lines.append(f"| {c.segment_id} | {c.distance_m:.0f} | {b} | {c.length_m:.0f} | {c.district or '-'} | "
                         f"{_fmt_speed(snap.speeds.get(c.segment_id))} |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", help="Herkese açık API kökü (örn. https://…/api/v1); verilmezse DB")
    parser.add_argument("--codes", help="Virgüllü lokasyon kodları (varsayılan: eşlemesi olmayanlar)")
    parser.add_argument("--max-distance-m", type=float, default=DEFAULT_MAX_DISTANCE_M)
    args = parser.parse_args()
    snap = load_from_api(args.api) if args.api else asyncio.run(load_from_db())
    codes = {c.strip() for c in args.codes.split(",")} if args.codes else None
    print(render(snap, codes, args.max_distance_m))


if __name__ == "__main__":
    main()
