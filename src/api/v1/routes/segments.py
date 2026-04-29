"""
Segment endpoint'leri:
  GET /segments/geometry  — koordinatlar (6 saat cache)
  GET /segments/traffic   — anlık trafik durumu (55s cache)
  GET /segments/live      — geriye dönük uyumluluk, geometry+traffic birleşik
"""

import json

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text

from config.settings import get_settings
from src.infrastructure.cache.redis_manager import get_redis
from src.infrastructure.database.connection import AsyncSessionLocal

router = APIRouter(prefix="/segments", tags=["segments"])

_GEO_CACHE_KEY      = "segments:geometry"
_TRAFFIC_CACHE_KEY  = "segments:traffic"
_LIVE_CACHE_KEY     = "segments:live"
_GEO_TTL            = 6 * 3600   # 6 saat — haftada 1 sync olduğu için uzun


def _traffic_ttl() -> int:
    return max(30, get_settings().tkm.segment_collect_interval_minutes * 60 - 5)


async def _cache_get(key: str) -> str | None:
    try:
        return await (await get_redis()).get(key)
    except Exception:
        return None


async def _cache_set(key: str, value: str, ttl: int) -> None:
    try:
        await (await get_redis()).setex(key, ttl, value)
    except Exception:
        pass


# ── GET /segments/geometry ────────────────────────────────────────────────────

@router.get("/geometry")
async def get_segment_geometry():
    """
    Tüm segment koordinatlarını döner. 6 saat cache'lenir.
    Yanıt: {segments: [{segment_id, coordinates: [[lon,lat],...], district}]}
    """
    cached = await _cache_get(_GEO_CACHE_KEY)
    if cached:
        return Response(content=cached, media_type="application/json",
                        headers={"X-Cache": "HIT"})

    async with AsyncSessionLocal() as session:
        rows = await session.execute(
            text("SELECT segment_id, coordinates, district FROM segment_geometry")
        )
        segments = []
        for row in rows:
            coords = row.coordinates
            if not coords or len(coords) < 2:
                continue
            # Compact array format: [segment_id, district, [[lon, lat], ...]]
            # 5 decimal places (~1m accuracy) — sufficient for road rendering
            valid_pts = [
                [round(pt[1], 5), round(pt[0], 5)]
                for pt in coords
                if pt is not None and len(pt) >= 2
            ]
            if len(valid_pts) < 2:
                continue
            segments.append([row.segment_id, row.district, valid_pts])

    payload = json.dumps({"segments": segments})
    await _cache_set(_GEO_CACHE_KEY, payload, _GEO_TTL)
    return Response(content=payload, media_type="application/json",
                    headers={"X-Cache": "MISS"})


# ── GET /segments/traffic ─────────────────────────────────────────────────────

@router.get("/traffic")
async def get_segment_traffic():
    """
    En son snapshot'taki trafik verilerini döner. ~55s cache'lenir.
    Yanıt: {updated_at, segments: [{segment_id, congestion_class, speed_kmh, data_time}]}
    """
    cached = await _cache_get(_TRAFFIC_CACHE_KEY)
    if cached:
        return Response(content=cached, media_type="application/json",
                        headers={"X-Cache": "HIT"})

    async with AsyncSessionLocal() as session:
        latest_ts = await session.scalar(
            text("SELECT MAX(collected_at) FROM segment_traffic")
        )
        if latest_ts is None:
            return JSONResponse({"updated_at": None, "segments": []})

        rows = await session.execute(text("""
            SELECT segment_id, congestion_class, speed_kmh, data_time
            FROM segment_traffic
            WHERE collected_at = :ts
        """), {"ts": latest_ts})

        segments = [
            {
                "segment_id":      row.segment_id,
                "congestion_class": row.congestion_class,
                "speed_kmh":       row.speed_kmh,
                "data_time":       row.data_time,
            }
            for row in rows
        ]

    payload = json.dumps({
        "updated_at": latest_ts.isoformat(),
        "segments": segments,
    }, default=str)
    await _cache_set(_TRAFFIC_CACHE_KEY, payload, _traffic_ttl())
    return Response(content=payload, media_type="application/json",
                    headers={"X-Cache": "MISS"})


# ── GET /segments/live (geriye dönük uyumluluk) ───────────────────────────────

@router.get("/live")
async def get_live_segments():
    """Geometry + traffic birleşik GeoJSON. 55s cache."""
    cached = await _cache_get(_LIVE_CACHE_KEY)
    if cached:
        return Response(content=cached, media_type="application/json",
                        headers={"X-Cache": "HIT"})

    async with AsyncSessionLocal() as session:
        latest_ts = await session.scalar(
            text("SELECT MAX(collected_at) FROM segment_traffic")
        )
        if latest_ts is None:
            return JSONResponse({"type": "FeatureCollection", "features": []})

        rows = await session.execute(text("""
            SELECT sg.segment_id, sg.coordinates, sg.district,
                   st.congestion_class, st.speed_kmh, st.data_time
            FROM segment_geometry sg
            LEFT JOIN segment_traffic st
                ON st.segment_id = sg.segment_id AND st.collected_at = :ts
        """), {"ts": latest_ts})

        features = []
        for row in rows:
            coords = row.coordinates
            if not coords or len(coords) < 2:
                continue
            features.append({
                "type": "Feature",
                "properties": {
                    "segment_id":      row.segment_id,
                    "district":        row.district,
                    "congestion_class": row.congestion_class,
                    "speed_kmh":       row.speed_kmh,
                    "data_time":       row.data_time,
                },
                "geometry": {"type": "LineString",
                             "coordinates": [[pt[1], pt[0]] for pt in coords]},
            })

    payload = json.dumps({
        "type": "FeatureCollection",
        "updated_at": latest_ts.isoformat(),
        "features": features,
    }, default=str)
    await _cache_set(_LIVE_CACHE_KEY, payload, _traffic_ttl())
    return Response(content=payload, media_type="application/json",
                    headers={"X-Cache": "MISS"})
