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


def _hour_files(hours, extra=()):
    return [f"hour={h:02d}/segment_traffic_2026-08-20_{h:02d}.parquet" for h in hours] + [
        f"hour={h:02d}/manifest.json" for h in hours] + list(extra)


class _Store:
    def __init__(self, hours_by_day=None):
        self.hours_by_day = hours_by_day or {}

    def day_hours(self, day):
        return set(self.hours_by_day.get(day, ()))


class _Breaker:
    def __init__(self):
        self.failures: list[tuple[str, str]] = []
        self.successes = 0

    async def is_open(self):
        return False

    async def record_failure(self, error, kind="other"):
        self.failures.append((error, kind))
        return False

    async def record_success(self):
        self.successes += 1


async def test_can_fetch_rules(fake_redis, tmp_path, monkeypatch):
    monkeypatch.setattr("src.infrastructure.rclone.list_paths", lambda *a, **k: _hour_files(range(24)))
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


async def test_deep_day_listed_before_download_and_skipped_when_b2_has_under_twenty_hours(
        fake_redis, tmp_path, monkeypatch):
    archive, seg = _settings(tmp_path)
    listed: list[str] = []
    listings = {
        "day=20": _hour_files([11, 12, 13], extra=["hour=14/segment_traffic_2026-08-20_14.parquet.sha256"]),
        "day=21": _hour_files(range(24)),
        "day=22": _hour_files(range(19)),
    }

    def fake_list(settings, remote_dir, **kwargs):
        listed.append(remote_dir)
        day = remote_dir.rsplit("/", 1)[1]
        if day == "day=23":
            raise RuntimeError("listeleme kotası")
        return listings[day]

    monkeypatch.setattr("src.infrastructure.rclone.list_paths", fake_list)
    deep = timedelta(days=120)
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=None, now=NOW, old_day_ttl=deep)

    assert not await fetcher.can_fetch(date(2026, 8, 20), {0})
    key = lw.B2_TRIED_KEY.format(day="2026-08-20")
    assert fake_redis.ttl[key] == int(deep.total_seconds())
    assert '"listed_hours": 3' in fake_redis.data[key]
    assert listed == ["b2:traffic-archive/segment_traffic/year=2026/month=08/day=20"]
    assert not await fetcher.can_fetch(date(2026, 8, 20), {0}) and len(listed) == 1   # işaretli: yeniden listelenmez

    assert await fetcher.can_fetch(date(2026, 8, 21), {0})                              # 24 saat: indirilebilir
    assert not await fetcher.can_fetch(date(2026, 8, 22), {0})                          # 19 saat
    # listeleme hatası: bu turda indirilmez, B2_RETRY_AFTER_ERROR sonra yeniden listelenir
    assert not await fetcher.can_fetch(date(2026, 8, 23), {0})
    key23 = lw.B2_TRIED_KEY.format(day="2026-08-23")
    assert fake_redis.data[key23] == "error:listing:RuntimeError"
    assert fake_redis.ttl[key23] == int(lw.B2_RETRY_AFTER_ERROR.total_seconds())
    assert fetcher.missing_days == [{"day": "2026-08-20", "hours": 3}, {"day": "2026-08-22", "hours": 19}]
    assert lw.B2_TRIED_KEY.format(day="2026-08-21") not in fake_redis.data
    assert len(listed) == 4


async def test_deep_listing_is_capped_per_run(fake_redis, tmp_path, monkeypatch):
    archive, seg = _settings(tmp_path)
    monkeypatch.setattr("src.infrastructure.rclone.list_paths", lambda *a, **k: [])
    monkeypatch.setattr(lw, "DEEP_LISTINGS_PER_RUN", 2)
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=None, now=NOW, old_day_ttl=timedelta(days=120))
    results = [await fetcher.can_fetch(date(2026, 8, d), {0}) for d in (1, 2, 3)]
    assert results == [False, False, False] and len(fetcher.missing_days) == 2
    assert lw.B2_TRIED_KEY.format(day="2026-08-03") not in fake_redis.data          # sonraki turda listelenir


async def test_rclone_download_error_feeds_breaker_and_is_retried_later(fake_redis, tmp_path, monkeypatch):
    from src.infrastructure.rclone import NETWORK, RcloneError

    archive, seg = _settings(tmp_path)

    def boom(*args, **kwargs):
        (tmp_path / "tmp" / "segfc_ingest" / "x").mkdir(parents=True)
        raise RcloneError("rclone copy başarısız (exit 1): dial tcp: i/o timeout", 1, "dial tcp: i/o timeout")

    monkeypatch.setattr("src.segment_forecast.ingest.ingest_from_b2", boom)
    breaker, events = _Breaker(), []

    async def notify(level, title, detail):
        events.append((level, title, detail))

    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=object(), now=NOW, breaker=breaker, notify=notify)
    await fetcher.fetch(date(2026, 12, 14))
    key = lw.B2_TRIED_KEY.format(day="2026-12-14")
    assert fake_redis.data[key] == "error:RcloneError"
    assert fake_redis.ttl[key] == int(lw.B2_RETRY_AFTER_ERROR.total_seconds())
    assert [kind for _, kind in breaker.failures] == [NETWORK]
    assert "2026-12-14 indirme" in breaker.failures[0][0]
    assert events == []
    assert not (tmp_path / "tmp" / "segfc_ingest").exists()


async def test_processing_error_warns_without_opening_breaker(fake_redis, tmp_path, monkeypatch, caplog):
    """Pi, 2026-12-20: rclone bitti, ingest_from_b2 içinden ssl el sıkışma zaman aşımı → kesici 'other' ile
    açılıyordu. Artık yalnız error log + warning; kesiciye yazılmaz, gün 24 saat sonra yeniden denenir."""
    archive, seg = _settings(tmp_path)

    def boom(*args, **kwargs):
        raise TimeoutError("_ssl.c:1001: The handshake operation timed out")

    monkeypatch.setattr("src.segment_forecast.ingest.ingest_from_b2", boom)
    breaker, events = _Breaker(), []

    async def notify(level, title, detail):
        events.append((level, title, detail))

    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=object(), now=NOW, breaker=breaker, notify=notify)
    with caplog.at_level("ERROR", logger=lw.logger.name):
        await fetcher.fetch(date(2026, 12, 18))
    key = lw.B2_TRIED_KEY.format(day="2026-12-18")
    assert fake_redis.data[key] == "error:TimeoutError"
    assert fake_redis.ttl[key] == int(lw.B2_RETRY_AFTER_INGEST_ERROR.total_seconds())
    assert breaker.failures == [] and breaker.successes == 0
    assert [(lvl, title) for lvl, title, _ in events] == [("warning", lw.INGEST_ERROR_TITLE)]
    assert "Hata (ağ): TimeoutError" in events[0][2] and "kapatılmadı" in events[0][2]
    assert any("rclone dışı hata" in r.getMessage() for r in caplog.records)


async def test_hourly_day_downloaded_only_for_pending_hours_in_b2_but_not_in_store(fake_redis, tmp_path, monkeypatch):
    listed: list[str] = []
    b2 = {"day=18": range(24), "day=17": range(24), "day=16": range(21)}

    def fake_list(settings, remote_dir, **kwargs):
        listed.append(remote_dir)
        return _hour_files(b2[remote_dir.rsplit("/", 1)[1]])

    monkeypatch.setattr("src.infrastructure.rclone.list_paths", fake_list)
    archive, seg = _settings(tmp_path)
    store = _Store({date(2026, 12, 18): range(24), date(2026, 12, 17): range(23), date(2026, 12, 16): range(21)})
    now = datetime(2026, 12, 20, 18, 25, tzinfo=UTC)
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=store, now=now)

    # Pi'deki 12-18: depoda 24/24; bekleyen saat (lokasyonun segmentleri o saat veri vermemiş) B2'den gelmez
    assert not await fetcher.can_fetch(date(2026, 12, 18), {6, 7})
    key = lw.B2_TRIED_KEY.format(day="2026-12-18")
    assert '"store_hours": 24' in fake_redis.data[key] and '"pending_hours": [6, 7]' in fake_redis.data[key]
    assert fake_redis.ttl[key] == int(lw.B2_TRIED_TTL.total_seconds())
    assert not await fetcher.can_fetch(date(2026, 12, 18), {6, 7}) and len(listed) == 1    # işaretli

    assert await fetcher.can_fetch(date(2026, 12, 17), {23})                     # B2'de var, depoda yok
    assert lw.B2_TRIED_KEY.format(day="2026-12-17") not in fake_redis.data
    assert not await fetcher.can_fetch(date(2026, 12, 16), {22})                 # TKM boşluğu: kaynakta da yok
    assert len(listed) == 3


async def test_listing_rclone_error_feeds_breaker(fake_redis, tmp_path, monkeypatch):
    from src.infrastructure.rclone import QUOTA, RcloneError

    def fake_list(settings, remote_dir, **kwargs):
        raise RcloneError("rclone lsf başarısız (exit 1): download cap exceeded", 1, "download cap exceeded")

    monkeypatch.setattr("src.infrastructure.rclone.list_paths", fake_list)
    archive, seg = _settings(tmp_path)
    breaker = _Breaker()
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=_Store(), now=NOW, breaker=breaker)
    assert not await fetcher.can_fetch(date(2026, 12, 14), {3})
    assert [kind for _, kind in breaker.failures] == [QUOTA]
    assert "2026-12-14 listeleme" in breaker.failures[0][0]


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
    # segment tahmini de kuyruğa atılır (2 dk ertelemeli), açılışı bloklamaz
    assert queue.jobs == ["location_startup_catchup", "segment_forecast_startup"]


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
