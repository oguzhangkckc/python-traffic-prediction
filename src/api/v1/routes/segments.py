"""
/api/v1/segments/live — anlık segment trafik durumu + geometri (GeoJSON)
"""

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text

from src.infrastructure.cache.redis_manager import get_redis
from src.infrastructure.database.connection import AsyncSessionLocal
from config.settings import get_settings

router = APIRouter(prefix="/segments", tags=["segments"])

_CACHE_KEY = "segments:live"


@router.get("/live")
async def get_live_segments():
    """
    Tüm segment geometrilerini anlık congestion_class ile birlikte GeoJSON döner.
    Frontend Leaflet GeoJSON katmanı için kullanılır.
    Redis'te TTL=55s ile cache'lenir.
    """
    settings = get_settings()
    ttl = max(30, settings.tkm.segment_collect_interval_minutes * 60 - 5)

    # 1. Cache hit — raw JSON string doğrudan döner
    try:
        redis = await get_redis()
        cached = await redis.get(_CACHE_KEY)
        if cached:
            return Response(content=cached, media_type="application/json",
                            headers={"X-Cache": "HIT"})
    except Exception:
        pass

    # Cache miss — DB'den çek
    async with AsyncSessionLocal() as session:
        latest_ts_row = await session.execute(
            text("SELECT MAX(collected_at) FROM segment_traffic")
        )
        latest_ts = latest_ts_row.scalar()

        if latest_ts is None:
            return JSONResponse({"type": "FeatureCollection", "features": []})

        rows = await session.execute(text("""
            SELECT
                sg.segment_id,
                sg.coordinates,
                sg.district,
                st.congestion_class,
                st.speed_kmh,
                st.data_time
            FROM segment_geometry sg
            LEFT JOIN segment_traffic st
                ON st.segment_id = sg.segment_id
                AND st.collected_at = :ts
        """), {"ts": latest_ts})

        features = []
        for row in rows:
            coords = row.coordinates
            if not coords or len(coords) < 2:
                continue
            geojson_coords = [[pt[1], pt[0]] for pt in coords]
            features.append({
                "type": "Feature",
                "properties": {
                    "segment_id": row.segment_id,
                    "district": row.district,
                    "congestion_class": row.congestion_class,
                    "speed_kmh": row.speed_kmh,
                    "data_time": row.data_time,
                },
                "geometry": {
                    "type": "LineString",
                    "coordinates": geojson_coords,
                },
            })

    payload = {
        "type": "FeatureCollection",
        "updated_at": latest_ts.isoformat() if latest_ts else None,
        "features": features,
    }

    # Cache'e yaz
    try:
        import json
        redis = await get_redis()
        await redis.setex(_CACHE_KEY, ttl, json.dumps(payload, default=str))
    except Exception:
        pass

    return JSONResponse(payload, headers={"X-Cache": "MISS"})
