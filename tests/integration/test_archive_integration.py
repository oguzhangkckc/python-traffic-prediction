"""Arşiv akışı gerçek dev DB ile (pytest -m integration): export → yükleme → doğrulama, koşullu silme,
kurtarma ve 'lost'. B2 yerine yerel klasörler (rclone local backend).

Gereken: docker/docker-compose.dev.yml timescaledb (5433), migration 0018, rclone. Tüm DB değişiklikleri
tek transaction'da yapılır ve test sonunda geri alınır (dev verisi korunur).
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from config.settings import ArchiveSettings, get_settings
from src.infrastructure.database import connection
from src.scripts.archive import config as arc_cfg
from src.scripts.archive import pipeline
from src.scripts.archive import state as arc_state
from src.scripts.archive.backstop import run_backstop
from src.scripts.archive.recovery import LOST, UPLOAD, run_recovery
from src.services import monitor_worker

RCLONE = shutil.which("rclone")
pytestmark = [pytest.mark.integration, pytest.mark.skipif(RCLONE is None, reason="rclone kurulu değil")]
TABLE = "segment_traffic"


@pytest.fixture
async def db(monkeypatch):
    engine = create_async_engine(get_settings().db.url)
    try:
        conn = await engine.connect()
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"Dev DB erişilemiyor: {type(exc).__name__}")
    trans = await conn.begin()
    factory = async_sessionmaker(
        bind=conn, class_=AsyncSession, expire_on_commit=False, join_transaction_mode="create_savepoint",
    )
    monkeypatch.setattr(connection, "AsyncSessionLocal", factory)
    await conn.execute(text("DELETE FROM segment_traffic"))
    await conn.execute(text("DELETE FROM archive_state WHERE table_name = 'segment_traffic'"))
    try:
        yield SimpleNamespace(conn=conn, factory=factory)
    finally:
        await trans.rollback()
        await conn.close()
        await engine.dispose()


def _settings(tmp_path: Path) -> ArchiveSettings:
    config = tmp_path / "rclone.conf"
    config.touch()
    return ArchiveSettings(
        _env_file=None, local_dir=tmp_path / "exports", b2_remote=str(tmp_path / "up"),
        download_remote=str(tmp_path / "down"), rclone_bin=RCLONE or "rclone", rclone_config=str(config),
        rclone_timeout_seconds=30, backstop_days=10, hour_lag=1,
    )


async def _insert_hour(conn, hour: datetime, segments: int = 3) -> None:
    for seg in range(segments):
        await conn.execute(
            text(
                "INSERT INTO segment_traffic (collected_at, segment_id, data_date, speed_kmh, congestion_class) "
                "VALUES (:at, :seg, :at, 42.0, 2)"
            ),
            {"at": hour + timedelta(minutes=5), "seg": 999_999_100 + seg},
        )


async def _rows(conn, hour: datetime) -> int:
    return (await conn.execute(
        text("SELECT count(*) FROM segment_traffic WHERE collected_at >= :lo AND collected_at < :hi"),
        {"lo": hour, "hi": hour + timedelta(hours=1)},
    )).scalar_one()


async def _status(factory, hour: datetime) -> str | None:
    async with factory() as session:
        row = await arc_state.get(session, TABLE, hour)
        return row.status if row else None


async def test_archive_backstop_recovery_and_lost_against_real_schema(db, tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    now = datetime.now(timezone.utc)
    current = now.replace(minute=0, second=0, microsecond=0)
    h1 = current - timedelta(days=12)
    h2 = h1 + timedelta(hours=1)
    h0 = h1 - timedelta(hours=1)
    recent = current - timedelta(hours=2)
    for hour in (h1, h2, recent):
        await _insert_hour(db.conn, hour)

    async with db.factory() as session:
        await pipeline.archive_one_hour(session, settings, h1)
    assert await _status(db.factory, h1) == "verified"
    assert (Path(arc_cfg.b2_dir_for(settings, TABLE, h1)) / arc_cfg.parquet_name(TABLE, h1)).exists()

    async def broken_upload(*args):
        raise RuntimeError("rclone upload_dir başarısız")

    with monkeypatch.context() as m:
        m.setattr(pipeline, "upload_dir", broken_upload)
        with pytest.raises(RuntimeError):
            async with db.factory() as session:
                await pipeline.archive_one_hour(session, settings, h2)
    async with db.factory() as session:
        row = await arc_state.get(session, TABLE, h2)
        assert (row.status, row.retry_count, row.row_count) == ("failed", 1, 3)
        assert row.last_attempt_at is not None and row.sha256
    assert arc_cfg.local_parquet_path(settings, TABLE, h2).exists()

    report = await run_backstop(db.factory, settings, now, lambda: 50.0)
    assert report.deleted == [h1, h2] and report.blocked == []
    assert [await _rows(db.conn, h) for h in (h1, h2, recent)] == [0, 0, 3]
    assert await _status(db.factory, h1) == "cleaned"
    assert await _status(db.factory, h2) == "failed"

    async with db.factory() as session:
        await arc_state.get_or_create_pending(session, TABLE, h0)
        await arc_state.mark_failed(session, TABLE, h0, "rclone upload_dir başarısız")
        await session.commit()
        assert await arc_state.oldest_unarchived_hour(session, TABLE, current) == recent

    stats = await monitor_worker.archive_stats(now)
    assert (stats.recovery_pending, stats.failed_count, stats.oldest_unarchived) == (2, 0, recent)

    dry = await run_recovery(db.factory, settings, now, dry_run=True)
    assert dry.candidates == [h0, h2]
    assert dry.actions[UPLOAD] == [h2] and dry.actions[LOST] == [h0]

    events: list[tuple[str, str, str]] = []

    async def record(level, title, detail):
        events.append((level, title, detail))

    # h2 az önce denendi (retry_count=1): 1 saatlik bekleme bitmeden yüklenmez
    first = await run_recovery(db.factory, settings, now, dry_run=False, notify_event=record)
    assert first.recovered == [] and first.deferred == 1 and first.marked_lost == [h0]
    assert await _status(db.factory, h0) == "lost"
    assert len(events) == 1 and events[0][1] == "Arşivde kalıcı kayıp saatler"

    later = now + timedelta(hours=2)
    done = await run_recovery(db.factory, settings, later, dry_run=False, notify_event=record)
    assert done.candidates == [h2] and done.recovered == [h2] and done.failed == []
    assert await _status(db.factory, h2) == "cleaned"
    assert (Path(arc_cfg.b2_dir_for(settings, TABLE, h2)) / arc_cfg.parquet_name(TABLE, h2)).exists()
    assert len(events) == 1

    stats = await monitor_worker.archive_stats(now)
    assert (stats.recovery_pending, stats.lost_count, stats.oldest_unarchived) == (0, 1, recent)
