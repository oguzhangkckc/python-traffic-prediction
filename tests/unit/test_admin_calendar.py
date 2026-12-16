"""/api/v1/admin/calendar-overrides: JWT, doğrulama, upsert/sil ve yazma sonrası cache yenileme (DB yok)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.v1.routes import admin
from src.data.preprocessors import holiday_calendar as hc
from src.infrastructure.database.connection import get_db


class FakeRepo:
    rows: dict[date, SimpleNamespace] = {}

    def __init__(self, session) -> None:
        pass

    async def list_all(self):
        return [self.rows[k] for k in sorted(self.rows)]

    async def upsert(self, day, kind, note):
        row = SimpleNamespace(date=day, kind=kind, note=note, created_at=datetime(2026, 12, 16, tzinfo=timezone.utc))
        self.rows[day] = row
        return row

    async def delete(self, day):
        return self.rows.pop(day, None) is not None


@pytest.fixture
def client(monkeypatch):
    FakeRepo.rows = {}
    refreshes = []

    async def refresh():
        refreshes.append(1)
        hc.set_overrides({k: r.kind for k, r in FakeRepo.rows.items()})

    async def no_db():
        yield None

    monkeypatch.setattr(admin, "CalendarOverrideRepository", FakeRepo)
    monkeypatch.setattr(hc, "refresh_calendar_overrides", refresh)
    app = FastAPI()
    app.include_router(admin.router, prefix="/api/v1")
    app.dependency_overrides[get_db] = no_db
    test_client = TestClient(app)
    test_client.headers["Authorization"] = f"Bearer {admin._make_token('admin')}"
    test_client.refreshes = refreshes
    hc.set_overrides({})
    yield test_client
    hc.set_overrides({})


URL = "/api/v1/admin/calendar-overrides"


def test_requires_jwt(client):
    anon = TestClient(client.app)
    assert anon.get(URL).status_code in (401, 403)
    assert anon.post(URL, json={"date": "2026-12-31", "kind": "holiday"}).status_code in (401, 403)
    assert anon.delete(f"{URL}/2026-12-31").status_code in (401, 403)
    bad = TestClient(client.app, headers={"Authorization": "Bearer nope"})
    assert bad.get(URL).status_code == 401


def test_post_get_delete_cycle_refreshes_cache(client):
    assert client.get(URL).json() == []  # /{table_name} catch-all'ına düşmüyor

    resp = client.post(URL, json={"date": "2026-12-31", "kind": "holiday", "note": "  köprü izni "})
    assert resp.status_code == 200
    assert resp.json()["note"] == "köprü izni" and resp.json()["package_name"] is None
    assert hc.is_holiday(date(2026, 12, 31))

    resp = client.post(URL, json={"date": "2026-10-29", "kind": "workday", "note": ""})
    assert resp.json()["package_name"] == "Cumhuriyet Bayramı" and resp.json()["note"] is None
    assert not hc.is_holiday(date(2026, 10, 29))

    client.post(URL, json={"date": "2026-12-31", "kind": "half_day"})
    listed = client.get(URL).json()
    assert [(r["date"], r["kind"]) for r in listed] == [("2026-10-29", "workday"), ("2026-12-31", "half_day")]

    assert client.delete(f"{URL}/2026-10-29").json() == {"deleted": "2026-10-29"}
    assert hc.is_holiday(date(2026, 10, 29))
    assert client.delete(f"{URL}/2026-10-29").status_code == 404
    assert len(client.refreshes) == 4


@pytest.mark.parametrize("body", [
    {"date": "2026-12-31", "kind": "bridge"},
    {"date": "31.12.2026", "kind": "holiday"},
    {"date": "2026-12-31", "kind": "holiday", "note": "x" * 501},
])
def test_validation(client, body):
    assert client.post(URL, json=body).status_code == 422
    assert client.refreshes == []


def test_refresh_failure_does_not_fail_write(client, monkeypatch):
    async def broken():
        raise ConnectionError("db down")

    monkeypatch.setattr(hc, "refresh_calendar_overrides", broken)
    assert client.post(URL, json={"date": "2026-12-31", "kind": "holiday"}).status_code == 200
    assert date(2026, 12, 31) in FakeRepo.rows
