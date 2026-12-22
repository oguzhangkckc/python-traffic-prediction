"""Faz 7.4: production'da varsayılan / boş / zayıf admin kimlik bilgisi → admin girişi ve token doğrulaması kapalı."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from config.settings import AdminSettings
from src.api.v1.routes import admin
from src.infrastructure.database.connection import get_db
from src.services import admin_credentials as ac

STRONG_PASSWORD = "dogru-at-pil-zimba-42"
STRONG_SECRET = "x" * 48


def test_development_never_blocks():
    assert ac.credential_problems("admin123", "change-me-in-production-32bytes!!", "development") == []
    assert ac.credential_problems("", "", "staging") == []


@pytest.mark.parametrize("password, secret, expected", [
    ("admin123", STRONG_SECRET, ["ADMIN_PASSWORD varsayılan değerde"]),
    ("change-me", STRONG_SECRET, ["ADMIN_PASSWORD varsayılan değerde"]),
    ("", STRONG_SECRET, ["ADMIN_PASSWORD boş"]),
    ("   ", STRONG_SECRET, ["ADMIN_PASSWORD boş"]),
    ("kisa-parola", STRONG_SECRET, ["ADMIN_PASSWORD 12 karakterden kısa"]),
    (STRONG_PASSWORD, "change-me-in-production-32bytes!!", ["ADMIN_JWT_SECRET varsayılan değerde"]),
    (STRONG_PASSWORD, None, ["ADMIN_JWT_SECRET boş"]),
    (STRONG_PASSWORD, "y" * 31, ["ADMIN_JWT_SECRET 32 bayttan kısa"]),
    ("admin123", "", ["ADMIN_PASSWORD varsayılan değerde", "ADMIN_JWT_SECRET boş"]),
])
def test_production_problems(password, secret, expected):
    assert ac.credential_problems(password, secret, "production") == expected


def test_strong_values_pass_and_limits_are_inclusive():
    assert ac.credential_problems(STRONG_PASSWORD, STRONG_SECRET, "production") == []
    assert ac.credential_problems("a" * 12, "b" * 32, "production") == []
    # Bayt sayılır, karakter değil: 16 Türkçe harf = 32 bayt
    assert ac.credential_problems(STRONG_PASSWORD, "ş" * 16, "production") == []
    assert ac.credential_problems(STRONG_PASSWORD, "ş" * 15 + "a", "production") == ["ADMIN_JWT_SECRET 32 bayttan kısa"]


def test_problem_texts_never_contain_the_value():
    value = "gizli-ama-kisa"
    problems = ac.credential_problems(value[:8], value[:8], "production")
    assert problems and all(value[:8] not in p for p in problems)
    assert value[:8] not in ac.disabled_detail(problems)


def test_known_defaults_cover_settings_and_env_example():
    fields = AdminSettings.model_fields
    assert fields["password"].default in ac.KNOWN_DEFAULT_PASSWORDS
    assert fields["jwt_secret"].default in ac.KNOWN_DEFAULT_JWT_SECRETS
    example = {}
    for line in Path(".env.example").read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key in ("ADMIN_PASSWORD", "ADMIN_JWT_SECRET"):
            example[key] = value.strip()
    assert set(example) == {"ADMIN_PASSWORD", "ADMIN_JWT_SECRET"}
    for key, value in example.items():
        known = ac.KNOWN_DEFAULT_PASSWORDS if key == "ADMIN_PASSWORD" else ac.KNOWN_DEFAULT_JWT_SECRETS
        assert value == "" or value in known, key


def _settings(password: str, secret: str, env: str):
    return SimpleNamespace(admin=SimpleNamespace(username="admin", password=password, jwt_secret=secret),
                           app=SimpleNamespace(app_env=env))


@pytest.fixture
def make_client(monkeypatch):
    def _make(password: str, secret: str, env: str) -> TestClient:
        monkeypatch.setattr(admin, "get_settings", lambda: _settings(password, secret, env))

        async def no_db():
            yield None

        app = FastAPI()
        app.include_router(admin.router, prefix="/api/v1")
        app.dependency_overrides[get_db] = no_db
        return TestClient(app)

    return _make


def test_production_default_password_rejects_login_with_clear_message(make_client):
    client = make_client("admin123", STRONG_SECRET, "production")
    resp = client.post("/api/v1/admin/login", json={"username": "admin", "password": "admin123"})
    assert resp.status_code == 503
    detail = resp.json()["detail"]
    assert "Admin girişi kapalı" in detail and "ADMIN_PASSWORD varsayılan değerde" in detail
    assert "admin123" not in detail


def test_production_default_jwt_secret_rejects_forged_tokens(make_client):
    # Varsayılan secret herkesçe bilinir: onunla imzalanmış token girişsiz admin yetkisi verirdi
    client = make_client(STRONG_PASSWORD, "change-me-in-production-32bytes!!", "production")
    token = admin._make_token("admin")
    resp = client.get("/api/v1/admin/calendar-overrides", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 503
    assert "ADMIN_JWT_SECRET varsayılan değerde" in resp.json()["detail"]


def test_production_strong_credentials_allow_login(make_client):
    client = make_client(STRONG_PASSWORD, STRONG_SECRET, "production")
    resp = client.post("/api/v1/admin/login", json={"username": "admin", "password": STRONG_PASSWORD})
    assert resp.status_code == 200 and resp.json()["access_token"]
    wrong = client.post("/api/v1/admin/login", json={"username": "admin", "password": "yanlis-parola-123"})
    assert wrong.status_code == 401


def test_development_defaults_still_allow_login(make_client):
    client = make_client("admin123", "change-me-in-production-32bytes!!", "development")
    resp = client.post("/api/v1/admin/login", json={"username": "admin", "password": "admin123"})
    assert resp.status_code == 200


async def test_report_round_trip_has_ttl_and_no_values(fake_redis):
    from datetime import datetime, timezone

    await ac.write_report(fake_redis, ["ADMIN_PASSWORD boş"], "production", datetime(2026, 12, 22, tzinfo=timezone.utc))
    assert fake_redis.ttl[ac.REPORT_KEY] == ac.REPORT_TTL_SECONDS
    assert (await ac.read_report(fake_redis))["problems"] == ["ADMIN_PASSWORD boş"]
