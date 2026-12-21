"""monitor_system gerçek dev DB + Redis ile (pytest -m integration).

Gereken: docker/docker-compose.dev.yml timescaledb (5433) + Redis (REDIS_PORT, örn. 6380).
DB değişiklikleri tek bir transaction içinde yapılır ve test sonunda geri alınır; Redis'te
ayrı bir db (15) kullanılır ve temizlenir.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import redis.asyncio as aioredis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from config.settings import get_settings
from src.infrastructure.database import connection
from src.infrastructure.notify.alerts import AlertManager
from src.services import monitor_worker
from src.services.job_heartbeat import mark_worker_started

pytestmark = pytest.mark.integration

REDIS_TEST_DB = 15
TEST_SEGMENT = 999_999_001


class Recorder:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, text: str) -> bool:
        self.sent.append(text)
        return True


@pytest.fixture
async def redis_client():
    settings = get_settings().redis
    client = aioredis.from_url(
        f"redis://{settings.host}:{settings.port}/{REDIS_TEST_DB}", decode_responses=True
    )
    try:
        await client.ping()
    except Exception as exc:
        await client.aclose()
        pytest.skip(f"Redis {settings.host}:{settings.port} erişilemiyor: {type(exc).__name__}")
    await client.flushdb()
    yield client
    await client.flushdb()
    await client.aclose()


@pytest.fixture
async def rolled_back_db(monkeypatch):
    engine = create_async_engine(get_settings().db.url)
    try:
        conn = await engine.connect()
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"Dev DB erişilemiyor: {type(exc).__name__}")
    trans = await conn.begin()
    factory = async_sessionmaker(
        bind=conn, class_=AsyncSession, expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    monkeypatch.setattr(connection, "AsyncSessionLocal", factory)
    try:
        yield conn
    finally:
        await trans.rollback()
        await conn.close()
        await engine.dispose()


async def _insert_reading(conn, at: datetime) -> None:
    await conn.execute(
        text(
            "INSERT INTO segment_traffic (collected_at, segment_id, data_date, speed_kmh, congestion_class) "
            "VALUES (:at, :seg, :at, 42.0, 2)"
        ),
        {"at": at, "seg": TEST_SEGMENT},
    )


def _settings():
    settings = get_settings()
    return SimpleNamespace(
        archive=settings.archive,
        monitor=SimpleNamespace(enabled=True, disk_path="/", healthcheck_ping_url=None),
        notify=settings.notify,
        tkm=settings.tkm,
        segment_forecast=SimpleNamespace(enabled=False, artifacts_dir=""),
    )


async def test_data_stale_fires_and_recovers(redis_client, rolled_back_db):
    conn = rolled_back_db
    now = datetime.now(timezone.utc)
    # Transaction içinde: dev DB'deki son 24 saatlik veriyi gizle (rollback ile geri gelir).
    await conn.execute(text("DELETE FROM segment_traffic WHERE collected_at > now() - interval '1 day'"))
    await _insert_reading(conn, now - timedelta(minutes=14))
    await mark_worker_started(redis_client, now)

    notifier = Recorder()
    clock = {"now": now}
    alerts = AlertManager(redis_client, notifier, clock=lambda: clock["now"])
    silences = {"collect_segment_traffic": timedelta(minutes=10)}

    await monitor_worker.run_monitor(redis_client, _settings(), alerts, now, silences)
    stale = [m for m in notifier.sent if "Canlı veri toplanmıyor" in m]
    assert stale and stale[0].startswith("🚨 CRITICAL")
    assert await redis_client.exists("alert:state:data_stale")

    status = json.loads(await redis_client.get(monitor_worker.STATUS_KEY))
    assert "data_stale" in status["open_alert_keys"]
    assert status["db_size_bytes"] > 0

    clock["now"] = now + timedelta(minutes=5)
    await monitor_worker.run_monitor(redis_client, _settings(), alerts, clock["now"], silences)
    assert len([m for m in notifier.sent if "Canlı veri toplanmıyor" in m]) == 1

    await _insert_reading(conn, now + timedelta(minutes=9))
    clock["now"] = now + timedelta(minutes=10)
    await monitor_worker.run_monitor(redis_client, _settings(), alerts, clock["now"], silences)
    assert "✅ Düzeldi: Canlı veri toplanmıyor (süre: 10 dk)" in notifier.sent
    assert not await redis_client.exists("alert:state:data_stale")


async def test_real_queries_against_schema(rolled_back_db):
    stats = await monitor_worker.archive_stats(datetime.now(timezone.utc))
    assert stats.failed_count >= 0 and stats.max_retry_unfinished >= 0
    await monitor_worker.latest_archived_hour()
    assert await monitor_worker.database_size_bytes() > 0
    await monitor_worker.latest_prediction_at()
    await monitor_worker.latest_collected_at()


async def _archive_row(conn, hour: datetime, status: str, retry: int = 0) -> None:
    await conn.execute(
        text(
            "INSERT INTO archive_state (table_name, hour_bucket, status, retry_count) "
            "VALUES ('segment_traffic', :h, :s, :r)"
        ),
        {"h": hour, "s": status, "r": retry},
    )


async def test_archive_stats_backlog_only_from_hours_with_data(rolled_back_db):
    conn = rolled_back_db
    now = datetime.now(timezone.utc)
    hour = now.replace(minute=0, second=0, microsecond=0)
    await conn.execute(text("DELETE FROM segment_traffic"))
    await conn.execute(text("DELETE FROM archive_state WHERE table_name = 'segment_traffic'"))
    for back in (5, 4, 3, 2):
        await _insert_reading(conn, hour - timedelta(hours=back, minutes=-10))
    await _archive_row(conn, hour - timedelta(hours=5), "verified")
    await _archive_row(conn, hour - timedelta(hours=4), "failed", 3)
    await _archive_row(conn, hour - timedelta(hours=30), "failed", 200)   # verisi yok → kurtarma
    await _archive_row(conn, hour - timedelta(hours=31), "pending")
    await _archive_row(conn, hour - timedelta(hours=40), "lost", 9)
    await _archive_row(conn, hour - timedelta(hours=41), "cleaned")

    stats = await monitor_worker.archive_stats(now)
    assert (stats.failed_count, stats.max_retry_unfinished) == (1, 3)
    assert stats.oldest_unarchived == hour - timedelta(hours=4)
    assert (stats.recovery_pending, stats.lost_count) == (2, 1)
    assert await monitor_worker.latest_archived_hour() == hour - timedelta(hours=5)

    await conn.execute(
        text("UPDATE archive_state SET status = 'verified' WHERE hour_bucket = :h"), {"h": hour - timedelta(hours=4)}
    )
    assert (await monitor_worker.archive_stats(now)).oldest_unarchived == hour - timedelta(hours=3)
