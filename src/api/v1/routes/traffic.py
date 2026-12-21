"""Trafik lokasyonu endpoint'leri."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from src.api.dependencies import get_traffic_repository
from src.core.interfaces import ITrafficRepository

router = APIRouter()

TrafficRepoDep = Annotated[ITrafficRepository, Depends(get_traffic_repository)]

# Frontend lokasyon tahminini hız / serbest akış oranıyla TKM sınıfına çevirir (congestion.js RATIO_BOUNDS);
# oran sınırları segment hızı / segment p90'ından (4 hafta) çıktı, serbest akış da aynı tanımla.
FREE_FLOW_DAYS = 28
FREE_FLOW_QUANTILE = 0.9
FREE_FLOW_MIN_HOURS = 50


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
    # Son FREE_FLOW_DAYS günün saatlik ölçülmüş hızının p90'ı; az veride None → frontend eski yoğunluk eşiklerine düşer
    free_flow_kmh: float | None = None


async def _free_flow(traffic_repo: ITrafficRepository) -> dict[int, float]:
    since = datetime.now(timezone.utc) - timedelta(days=FREE_FLOW_DAYS)
    return await traffic_repo.get_free_flow_speeds(since, FREE_FLOW_QUANTILE, FREE_FLOW_MIN_HOURS)


def _to_out(loc, free_flow: dict[int, float]) -> LocationOut:
    segment_ids = list(loc.segment_ids or [])
    ff = free_flow.get(loc.id) if loc.id is not None else None
    return LocationOut(
        code=loc.code,
        name=loc.name,
        lat=loc.lat,
        lon=loc.lon,
        type=getattr(loc.type, "value", loc.type) if loc.type else "bridge",
        segment_id=segment_ids[0] if segment_ids else None,
        segment_ids=segment_ids,
        free_flow_kmh=round(ff, 1) if ff else None,
    )


@router.get("/locations", response_model=list[LocationOut], summary="Tüm trafik noktaları")
async def list_locations(
    traffic_repo: TrafficRepoDep,
) -> list[LocationOut]:
    """`is_active = TRUE` olan tüm lokasyonları listeler."""
    locations = await traffic_repo.get_all_active_locations()
    free_flow = await _free_flow(traffic_repo)
    return [_to_out(loc, free_flow) for loc in locations]


@router.get("/locations/{code}", response_model=LocationOut, summary="Lokasyon detayı")
async def get_location(
    code: str,
    traffic_repo: TrafficRepoDep,
) -> LocationOut:
    """Kod ile lokasyon detaylarını döner."""
    loc = await traffic_repo.get_location_by_code(code.upper())
    if not loc:
        raise HTTPException(status_code=404, detail=f"Location '{code}' not found.")
    return _to_out(loc, await _free_flow(traffic_repo))
