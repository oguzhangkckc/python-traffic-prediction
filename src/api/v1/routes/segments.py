"""
/api/v1/segments/live — anlık segment trafik durumu + geometri (GeoJSON)
"""

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from src.infrastructure.database.connection import AsyncSessionLocal

router = APIRouter(prefix="/segments", tags=["segments"])


@router.get("/live")
async def get_live_segments():
    """
    Tüm segment geometrilerini anlık congestion_class ile birlikte GeoJSON döner.
    Frontend Leaflet GeoJSON katmanı için kullanılır.
    """
    async with AsyncSessionLocal() as session:
        # En son toplanan trafik snapshot'ının zamanı
        latest_ts_row = await session.execute(
            text("SELECT MAX(collected_at) FROM segment_traffic")
        )
        latest_ts = latest_ts_row.scalar()

        if latest_ts is None:
            return JSONResponse({"type": "FeatureCollection", "features": []})

        # Geometry + o anki trafik durumu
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
            # GeoJSON koordinat sırası: [lon, lat]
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

    return JSONResponse({
        "type": "FeatureCollection",
        "updated_at": latest_ts.isoformat() if latest_ts else None,
        "features": features,
    })
