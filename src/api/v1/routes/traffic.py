"""Trafik lokasyonu endpoint'leri."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter()


class LocationOut(BaseModel):
    code: str
    name: str
    lat: float
    lon: float
    type: str
    segment_id: int | None = None


# Başlangıç için statik liste — DB entegrasyonu Faz 2'de gelecek
LOCATIONS = [
    LocationOut(code="FSM_AVRUPA", name="FSM Boğaz Köprüsü - Avrupa Girişi",
                lat=41.0879, lon=29.0544, type="bridge", segment_id=472),
    LocationOut(code="FSM_ANADOLU", name="FSM Boğaz Köprüsü - Anadolu Girişi",
                lat=41.0743, lon=29.0606, type="bridge", segment_id=10472),
]


@router.get("/locations", response_model=list[LocationOut], summary="Tüm trafik noktaları")
async def list_locations() -> list[LocationOut]:
    """İzlenen tüm trafik lokasyonlarını listeler."""
    return LOCATIONS


@router.get("/locations/{code}", response_model=LocationOut, summary="Lokasyon detayı")
async def get_location(code: str) -> LocationOut:
    """Kod ile lokasyon detaylarını döner."""
    from fastapi import HTTPException
    loc = next((l for l in LOCATIONS if l.code == code.upper()), None)
    if not loc:
        raise HTTPException(status_code=404, detail=f"Location '{code}' not found.")
    return loc
