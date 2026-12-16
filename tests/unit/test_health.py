"""/api/v1/health: eski alanlar aynen, yeni alanlar Redis'ten (DB/Redis bağlantısı sahte)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.v1.routes import health
from src.services.monitor_worker import STATUS_KEY
from src.services.tkm_metrics import LAST_COLLECTED_KEY

OLD_FIELDS = {"status", "database", "cache", "version"}


@pytest.fixture
def client(fake_redis, monkeypatch):
    state = {"db": True, "redis": True}

    async def db_ok():
        return state["db"]

    async def redis_ok():
        return state["redis"]

    async def get_redis():
        return fake_redis

    monkeypatch.setattr(health, "check_db_connection", db_ok)
    monkeypatch.setattr(health, "check_redis_connection", redis_ok)
    monkeypatch.setattr(health, "get_redis", get_redis)
    app = FastAPI()
    app.include_router(health.router, prefix="/api/v1")
    test_client = TestClient(app)
    test_client.state = state
    return test_client


def _now() -> datetime:
    return datetime.now(timezone.utc)


def test_without_monitor_data_old_contract_intact(client):
    body = client.get("/api/v1/health").json()
    assert OLD_FIELDS <= set(body)
    assert body["status"] == "healthy" and body["database"] is True and body["cache"] is True
    assert body["data_age_seconds"] is None and body["jobs"] == {}


def test_new_fields_from_monitor_status(client, fake_redis):
    now = _now()
    fake_redis.data[STATUS_KEY] = json.dumps({
        "checked_at": now.isoformat(),
        "data_latest_at": (now - timedelta(minutes=1)).isoformat(),
        "archive_backlog_hours": 1.2,
        "open_alerts": 1,
        "jobs": {"collect_segment_traffic": now.isoformat(), "write_daily_manifest": None},
    })
    body = client.get("/api/v1/health").json()
    assert body["status"] == "healthy"
    assert 55 <= body["data_age_seconds"] <= 65
    assert body["archive_backlog_hours"] == 1.2
    assert body["open_alerts"] == 1
    assert body["jobs"]["write_daily_manifest"] is None
    assert body["monitor_checked_at"] == now.isoformat()


def test_stale_data_is_degraded(client, fake_redis):
    fake_redis.data[LAST_COLLECTED_KEY] = (_now() - timedelta(minutes=11)).isoformat()
    body = client.get("/api/v1/health").json()
    assert body["status"] == "degraded" and body["data_age_seconds"] > 600


def test_monitor_ran_but_no_data_is_degraded(client, fake_redis):
    fake_redis.data[STATUS_KEY] = json.dumps({"checked_at": _now().isoformat(), "data_latest_at": None})
    assert client.get("/api/v1/health").json()["status"] == "degraded"


def test_redis_down_keeps_old_behaviour(client, fake_redis):
    client.state["redis"] = False
    fake_redis.fail = True
    body = client.get("/api/v1/health").json()
    assert body["status"] == "degraded" and body["cache"] is False
    assert body["open_alerts"] is None


def test_unreadable_status_does_not_break_endpoint(client, fake_redis):
    fake_redis.data[STATUS_KEY] = "{bozuk json"
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"
