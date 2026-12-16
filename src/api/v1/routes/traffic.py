"""Trafik lokasyonu endpoint'leri."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from src.api.dependencies import get_traffic_repository
from src.core.interfaces import ITrafficRepository

router = APIRouter()

TrafficRepoDep = Annotated[ITrafficRepository, Depends(get_traffic_repository)]


class LocationOut(BaseModel):
    code: str
    name: str
    lat: float
    lon: float
    type: str
    # Eşlemesi olmayan lokasyonda None → harita o yolu boyamaz. Frontend tek id bekliyor
    # (birincil segment); tüm liste segment_ids'te.
    segment_id: int | None = None
    segment_ids: list[int] = []


def _to_out(loc) -> LocationOut:
    segment_ids = list(loc.segment_ids or [])
    return LocationOut(
        code=loc.code,
        name=loc.name,
        lat=loc.lat,
        lon=loc.lon,
        type=getattr(loc.type, "value", loc.type) if loc.type else "bridge",
        segment_id=segment_ids[0] if segment_ids else None,
        segment_ids=segment_ids,
    )


@router.get("/locations", response_model=list[LocationOut], summary="Tüm trafik noktaları")
async def list_locations(
    traffic_repo: TrafficRepoDep,
) -> list[LocationOut]:
    """`is_active = TRUE` olan tüm lokasyonları listeler."""
    locations = await traffic_repo.get_all_active_locations()
    return [_to_out(loc) for loc in locations]


@router.get("/locations/{code}", response_model=LocationOut, summary="Lokasyon detayı")
async def get_location(
    code: str,
    traffic_repo: TrafficRepoDep,
) -> LocationOut:
    """Kod ile lokasyon detaylarını döner."""
    loc = await traffic_repo.get_location_by_code(code.upper())
    if not loc:
        raise HTTPException(status_code=404, detail=f"Location '{code}' not found.")
    return _to_out(loc)
