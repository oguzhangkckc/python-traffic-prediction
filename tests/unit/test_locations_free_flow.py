"""/api/v1/locations: serbest akış hızı (free_flow_kmh) repository'den, az veride None (DB yok)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.dependencies import get_traffic_repository
from src.api.v1.routes import traffic
from src.core.entities.models import TrafficLocation


class FakeRepo:
    def __init__(self) -> None:
        self.calls = []
        self.locations = [
            TrafficLocation(id=1, code="FSM_AVRUPA", name="FSM", lat=41.09, lon=29.05, segment_ids=[472]),
            TrafficLocation(id=2, code="KUMKAPI", name="Kumkapı", lat=41.0, lon=28.96),
        ]

    async def get_all_active_locations(self):
        return self.locations

    async def get_location_by_code(self, code):
        return next((loc for loc in self.locations if loc.code == code), None)

    async def get_free_flow_speeds(self, since, quantile=0.9, min_hours=50):
        self.calls.append((since, quantile, min_hours))
        return {1: 95.04}


@pytest.fixture
def client_repo():
    repo = FakeRepo()
    app = FastAPI()
    app.include_router(traffic.router, prefix="/api/v1")
    app.dependency_overrides[get_traffic_repository] = lambda: repo
    return TestClient(app), repo


def test_locations_carry_free_flow_or_none(client_repo):
    client, repo = client_repo
    body = {loc["code"]: loc for loc in client.get("/api/v1/locations").json()}
    assert body["FSM_AVRUPA"]["free_flow_kmh"] == 95.0
    assert body["KUMKAPI"]["free_flow_kmh"] is None  # ölçümü az: frontend eski yoğunluk eşiklerine düşer

    since, quantile, min_hours = repo.calls[0]
    assert (quantile, min_hours) == (0.9, 50)
    assert abs(datetime.now(timezone.utc) - since - timedelta(days=28)) < timedelta(minutes=1)


def test_location_detail_carries_free_flow(client_repo):
    client, _ = client_repo
    assert client.get("/api/v1/locations/fsm_avrupa").json()["free_flow_kmh"] == 95.0
    assert client.get("/api/v1/locations/YOK").status_code == 404
