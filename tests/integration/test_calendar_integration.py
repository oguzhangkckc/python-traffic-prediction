"""calendar_overrides gerçek dev DB ile (pytest -m integration).

Gereken: docker/docker-compose.dev.yml timescaledb (5433), migration 0016 uygulanmış.
Tüm yazmalar tek bir transaction içinde yapılır ve test sonunda geri alınır.
"""

from __future__ import annotations

from datetime import date

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from config.settings import get_settings
from src.api.v1.routes import admin
from src.data.preprocessors import holiday_calendar as hc
from src.data.repositories.calendar_override_repository import CalendarOverrideRepository
from src.infrastructure.database import connection

pytestmark = pytest.mark.integration


@pytest.fixture
async def session_factory(monkeypatch):
    engine = create_async_engine(get_settings().db.url)
    try:
        conn = await engine.connect()
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"Dev DB erişilemiyor: {type(exc).__name__}")
    trans = await conn.begin()
    if (await conn.scalar(text("SELECT to_regclass('calendar_overrides')"))) is None:
        await trans.rollback()
        await conn.close()
        await engine.dispose()
        pytest.skip("calendar_overrides yok — önce python -m src.scripts.migrate")
    await conn.execute(text("DELETE FROM calendar_overrides"))
    factory = async_sessionmaker(
        bind=conn, class_=AsyncSession, expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    monkeypatch.setattr(connection, "AsyncSessionLocal", factory)
    hc.set_overrides({})
    try:
        yield factory
    finally:
        hc.set_overrides({})
        await trans.rollback()
        await conn.close()
        await engine.dispose()


async def test_empty_table_means_package_only(session_factory):
    assert await hc.refresh_calendar_overrides() == 0
    assert hc.is_holiday(date(2026, 10, 29)) and not hc.is_holiday(date(2026, 12, 31))


async def test_repository_upsert_delete_and_refresh(session_factory):
    async with session_factory() as session:
        repo = CalendarOverrideRepository(session)
        row = await repo.upsert(date(2026, 12, 31), "holiday", "köprü")
        assert row.kind == "holiday" and row.created_at is not None
        row = await repo.upsert(date(2026, 12, 31), "half_day", None)
        assert row.kind == "half_day" and row.note is None
        await repo.upsert(date(2026, 10, 29), "workday", "deneme")
        assert [r.date for r in await repo.list_all()] == [date(2026, 10, 29), date(2026, 12, 31)]

    assert await hc.refresh_calendar_overrides() == 2
    assert not hc.is_holiday(date(2026, 10, 29))
    assert hc.is_half_day(date(2026, 12, 31))

    async with session_factory() as session:
        repo = CalendarOverrideRepository(session)
        assert await repo.delete(date(2026, 10, 29)) is True
        assert await repo.delete(date(2026, 10, 29)) is False
    await hc.refresh_calendar_overrides()
    assert hc.is_holiday(date(2026, 10, 29))


async def test_check_constraint_rejects_unknown_kind(session_factory):
    async with session_factory() as session:
        with pytest.raises(IntegrityError):
            await session.execute(text("INSERT INTO calendar_overrides (date, kind) VALUES ('2026-12-30', 'bridge')"))
        await session.rollback()


async def test_admin_api_end_to_end(session_factory):
    app = FastAPI()
    app.include_router(admin.router, prefix="/api/v1")
    headers = {"Authorization": f"Bearer {admin._make_token('admin')}"}
    url = "/api/v1/admin/calendar-overrides"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=headers) as client:
        resp = await client.post(url, json={"date": "2026-12-31", "kind": "holiday", "note": "yılbaşı köprüsü"})
        assert resp.status_code == 200, resp.text
        assert hc.is_holiday(date(2026, 12, 31))  # POST sonrası cache anında yenilendi
        listed = (await client.get(url)).json()
        assert [(r["date"], r["kind"], r["note"]) for r in listed] == [("2026-12-31", "holiday", "yılbaşı köprüsü")]
        assert (await client.delete(f"{url}/2026-12-31")).status_code == 200
        assert not hc.is_holiday(date(2026, 12, 31))
        assert (await client.get(url)).json() == []
