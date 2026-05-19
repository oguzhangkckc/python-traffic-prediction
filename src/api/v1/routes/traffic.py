"""Trafik lokasyonu endpoint'leri."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from src.api.dependencies import get_traffic_repository
from src.core.interfaces import ITrafficRepository

router = APIRouter()


class LocationOut(BaseModel):
    code: str
    name: str
    lat: float
    lon: float
    type: str
    segment_id: int | None = None


# location_code → TKM segment_traffic.segment_id
# Sadece bilinen dedektör-segment eşlemeleri. Diğer lokasyonlar için segment_id None döner →
# harita o yolu boyamaz, /comparison endpoint'i 'actual' verisi olmadan döner.
LOCATION_SEGMENT_MAP: dict[str, int] = {
    "FSM_AVRUPA":                472,    # FSM Avrupa Girişi — gidiş (Avrupa → Anadolu)
    "FSM_AVRUPA_DONUS":          10472,  # FSM Avrupa Girişi — dönüş (Anadolu → Avrupa)
    "D100_15TEMMUZ_AVRUPA":      10444,  # D100 15 Temmuz Köprüsü Avrupa — gidiş
    "D100_15TEMMUZ_AVRUPA_DONUS": 444,   # D100 15 Temmuz Köprüsü Avrupa — dönüş
}


def _to_out(loc) -> LocationOut:
    return LocationOut(
        code=loc.code,
        name=loc.name,
        lat=loc.lat,
        lon=loc.lon,
        type=getattr(loc.type, "value", loc.type) if loc.type else "bridge",
        segment_id=LOCATION_SEGMENT_MAP.get(loc.code),
    )


@router.get("/locations", response_model=list[LocationOut], summary="Tüm trafik noktaları")
async def list_locations(
    traffic_repo: ITrafficRepository = Depends(get_traffic_repository),
) -> list[LocationOut]:
    """`is_active = TRUE` olan tüm lokasyonları listeler."""
    locations = await traffic_repo.get_all_active_locations()
    return [_to_out(loc) for loc in locations]


@router.get("/locations/{code}", response_model=LocationOut, summary="Lokasyon detayı")
async def get_location(
    code: str,
    traffic_repo: ITrafficRepository = Depends(get_traffic_repository),
) -> LocationOut:
    """Kod ile lokasyon detaylarını döner."""
    loc = await traffic_repo.get_location_by_code(code.upper())
    if not loc:
        raise HTTPException(status_code=404, detail=f"Location '{code}' not found.")
    return _to_out(loc)
