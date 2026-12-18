"""location_worker: B2 günü getirme kuralları ve açılış catch-up'ın on_startup'ı bloklamaması."""

from __future__ import annotations

import asyncio
import threading
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.services import location_worker as lw

UTC = timezone.utc
NOW = datetime(2026, 12, 16, 2, 25, tzinfo=UTC)


def _settings(tmp_path, enabled=True, remote="b2:traffic-archive"):
    archive = SimpleNamespace(enabled=enabled, b2_remote=remote)
    seg = SimpleNamespace(tmp_dir=str(tmp_path / "tmp"), bin_minutes=15, duckdb_threads=2, duckdb_memory_limit="512MB")
    return archive, seg


async def test_can_fetch_rules(fake_redis, tmp_path):
    archive, seg = _settings(tmp_path)
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=None, now=NOW)
    assert await fetcher.can_fetch(date(2026, 12, 14), {0})
    # dün 00:00'da bitti; son saatin arşivi için 2 saat pay → 02:00'dan sonra
    assert await fetcher.can_fetch(date(2026, 12, 15), {0})
    early = lw.ArchiveB2Fetcher(fake_redis, archive, seg, None, now=NOW - timedelta(minutes=30))
    assert not await early.can_fetch(date(2026, 12, 15), {0})
    assert not await fetcher.can_fetch(date(2026, 12, 16), {0})

    await fake_redis.set(lw.B2_TRIED_KEY.format(day="2026-12-14"), "{}")
    assert not await fetcher.can_fetch(date(2026, 12, 14), {0})

    disabled = lw.ArchiveB2Fetcher(fake_redis, *_settings(tmp_path, enabled=False), None, NOW)
    assert not await disabled.can_fetch(date(2026, 12, 13), {0})
    no_remote = lw.ArchiveB2Fetcher(fake_redis, *_settings(tmp_path, remote=""), None, NOW)
    assert not await no_remote.can_fetch(date(2026, 12, 13), {0})


async def test_fetch_marks_day_and_cleans_tmp(fake_redis, tmp_path, monkeypatch):
    archive, seg = _settings(tmp_path)
    calls = []
    key = lw.B2_TRIED_KEY.format(day="2026-12-14")

    def fake_ingest(arch, store, start, end, tmp_dir, bin_minutes, overwrite, threads, *, memory_limit, merge):
        calls.append((start, end, overwrite, merge, threads, memory_limit, fake_redis.data.get(key)))
        (tmp_dir / start.isoformat()).mkdir(parents=True)
        return {"days_written": 1, "days_missing": 0, "rows": 1152, "missing_hours": {}}

    monkeypatch.setattr("src.segment_forecast.ingest.ingest_from_b2", fake_ingest)
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=object(), now=NOW)
    await fetcher.fetch(date(2026, 12, 14))
    # depo günü asla ezilmez: birleştirilir
    assert calls == [(date(2026, 12, 14), date(2026, 12, 14), False, True, 2, "512MB", lw.B2_IN_PROGRESS)]
    assert fake_redis.ttl[key] == int(lw.B2_TRIED_TTL.total_seconds())
    assert not (tmp_path / "tmp" / "segfc_ingest").exists()


async def test_deep_history_days_marked_longer_for_retrain(fake_redis, tmp_path, monkeypatch):
    archive, seg = _settings(tmp_path)

    def fake_ingest(arch, store, start, end, tmp_dir, *args, **kwargs):
        return {"days_written": 0, "days_missing": 1, "rows": 0, "missing_hours": {}}

    monkeypatch.setattr("src.segment_forecast.ingest.ingest_from_b2", fake_ingest)
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=object(), now=NOW,
                                  old_day_ttl=timedelta(days=120))
    for day in (date(2026, 12, 10), date(2026, 7, 1)):
        await fetcher.fetch(day)
    # saatlik job'un penceresindeki gün normal süreyle, derin geçmiş uzun süreyle işaretlenir
    assert fake_redis.ttl[lw.B2_TRIED_KEY.format(day="2026-12-10")] == int(lw.B2_TRIED_TTL.total_seconds())
    assert fake_redis.ttl[lw.B2_TRIED_KEY.format(day="2026-07-01")] == 120 * 86400


async def test_fetch_error_is_retried_later_and_does_not_raise(fake_redis, tmp_path, monkeypatch):
    archive, seg = _settings(tmp_path)

    def boom(*args, **kwargs):
        (tmp_path / "tmp" / "segfc_ingest" / "x").mkdir(parents=True)
        raise RuntimeError("rclone 403")

    monkeypatch.setattr("src.segment_forecast.ingest.ingest_from_b2", boom)
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=object(), now=NOW)
    await fetcher.fetch(date(2026, 12, 14))
    key = lw.B2_TRIED_KEY.format(day="2026-12-14")
    assert fake_redis.data[key] == "error:RuntimeError"
    assert fake_redis.ttl[key] == int(lw.B2_RETRY_AFTER_ERROR.total_seconds())
    assert not (tmp_path / "tmp" / "segfc_ingest").exists()


async def test_cancelled_fetch_keeps_day_marked_and_thread_cleans_tmp(fake_redis, tmp_path, monkeypatch):
    archive, seg = _settings(tmp_path)
    base = tmp_path / "tmp" / "segfc_ingest"
    started, release = threading.Event(), threading.Event()

    def slow_ingest(*args, **kwargs):
        base.mkdir(parents=True)
        started.set()
        release.wait(5)
        return {"rows": 0}

    monkeypatch.setattr("src.segment_forecast.ingest.ingest_from_b2", slow_ingest)
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=object(), now=NOW)
    task = asyncio.create_task(fetcher.fetch(date(2026, 12, 14)))
    await asyncio.to_thread(started.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    key = lw.B2_TRIED_KEY.format(day="2026-12-14")
    assert fake_redis.data[key] == lw.B2_IN_PROGRESS
    assert fake_redis.ttl[key] == int(lw.B2_RETRY_AFTER_ERROR.total_seconds())
    assert not await fetcher.can_fetch(date(2026, 12, 14), {0})
    assert base.exists()

    release.set()
    for _ in range(100):
        if not base.exists():
            break
        await asyncio.sleep(0.02)
    assert not base.exists()


class _Queue:
    def __init__(self, fail=False) -> None:
        self.jobs: list[str] = []
        self.fail = fail

    async def enqueue_job(self, name, *args, **kwargs):
        if self.fail:
            raise ConnectionError("redis down")
        self.jobs.append(name)


async def test_enqueue_startup_catchup_only_enqueues(monkeypatch):
    async def must_not_run(ctx):
        raise AssertionError("catch-up on_startup içinde çalıştırılmamalı")

    monkeypatch.setattr(lw, "location_startup_catchup", must_not_run)
    queue = _Queue()
    await lw.enqueue_startup_catchup({"redis": queue})
    assert queue.jobs == ["location_startup_catchup"]
    await lw.enqueue_startup_catchup({})                       # redis yoksa sessizce geç
    await lw.enqueue_startup_catchup({"redis": _Queue(fail=True)})


async def test_unified_startup_returns_without_waiting_for_catchup(monkeypatch):
    from src.services import job_manager

    async def noop(*args, **kwargs):
        return None

    gate = asyncio.Event()

    async def slow_catchup(ctx):
        await gate.wait()

    monkeypatch.setattr("src.infrastructure.logging.setup.setup_logging", lambda: None)
    monkeypatch.setattr(job_manager, "_monitoring_startup", noop)
    monkeypatch.setattr(job_manager, "calendar_startup", noop)
    monkeypatch.setattr(job_manager, "_prediction_startup", noop)
    monkeypatch.setattr(job_manager, "_segment_startup", noop)
    monkeypatch.setattr(lw, "location_startup_catchup", slow_catchup)
    queue = _Queue()
    await asyncio.wait_for(job_manager._unified_startup({"redis": queue}), timeout=2)
    assert queue.jobs == ["location_startup_catchup"]


@pytest.mark.parametrize("hours", [lw.MATERIALIZE_HOURS])
async def test_materialize_job_window_and_failure(monkeypatch, hours):
    seen = []

    async def fake_range(factory, lo, hi):
        seen.append((lo, hi))
        return 3

    monkeypatch.setattr(lw, "materialize_range", fake_range)
    monkeypatch.setattr(lw, "_utcnow", lambda: datetime(2026, 12, 16, 10, 5, 12, tzinfo=UTC))
    assert await lw.materialize_location_measurements({}) == 3
    assert seen == [(datetime(2026, 12, 16, 10 - hours, tzinfo=UTC), datetime(2026, 12, 16, 10, tzinfo=UTC))]

    async def broken(factory, lo, hi):
        raise RuntimeError("db down")

    monkeypatch.setattr(lw, "materialize_range", broken)
    assert await lw.materialize_location_measurements({}) is False


async def test_sync_location_segments_runs_guard_then_swap_and_reports_failure(monkeypatch, fake_redis):
    calls = []
    now = datetime(2026, 12, 17, 5, 0, 3, tzinfo=UTC)

    async def guard(factory, alerts, at, *, min_coverage, max_remaps):
        calls.append(("guard", at, min_coverage, max_remaps))
        return {"checked": 12, "remapped": [], "unresolved": []}

    async def swaps(factory, alerts, at, redis=None):
        calls.append(("swap", at))
        assert redis is fake_redis
        return [{"pair": ["KUMKAPI", "KUMKAPI_DONUS"], "suspect": False}]

    async def redis():
        return fake_redis

    monkeypatch.setattr(lw, "guard_mappings", guard)
    monkeypatch.setattr(lw, "check_direction_swaps", swaps)
    monkeypatch.setattr(lw, "_utcnow", lambda: now)
    monkeypatch.setattr("src.infrastructure.cache.redis_manager.get_redis", redis)
    out = await lw.sync_location_segments({})
    assert calls == [("guard", now, 0.80, 3), ("swap", now)]
    assert out["checked"] == 12 and out["swap"][0]["suspect"] is False

    async def broken(factory, alerts, at, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(lw, "guard_mappings", broken)
    assert await lw.sync_location_segments({}) is False
