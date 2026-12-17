"""B2 indirme devre kesici ve backfill'in yerel arşiv / B2 getiricileriyle kullanımı."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from src.services import location_worker as lw
from src.services.b2_download_breaker import FAILURES_KEY, OPEN_FOR, OPEN_UNTIL_KEY, DownloadBreaker

UTC = timezone.utc
NOW = datetime(2026, 12, 16, 2, 25, tzinfo=UTC)


class Events:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    async def __call__(self, level: str, title: str, detail: str) -> None:
        self.sent.append((level, title, detail))


async def test_two_consecutive_failures_close_for_24h_with_one_warning(fake_redis):
    events = Events()
    breaker = DownloadBreaker(fake_redis, NOW, events)
    assert await breaker.record_failure("e1") is False
    assert not await breaker.is_open() and events.sent == []

    assert await breaker.record_failure("Couldn't connect f003") is True
    assert await breaker.open_until() == NOW + OPEN_FOR
    assert len(events.sent) == 1
    level, title, detail = events.sent[0]
    assert (level, title) == ("warning", "B2 indirme yolu 24 saat kapatıldı")
    assert "Couldn't connect f003" in detail and "ARCHIVE_DOWNLOAD_REMOTE" in detail

    later = DownloadBreaker(fake_redis, NOW + OPEN_FOR - timedelta(minutes=1), events)
    assert await later.is_open()
    expired = DownloadBreaker(fake_redis, NOW + OPEN_FOR, events)
    assert not await expired.is_open()


async def test_half_open_failure_closes_again_and_success_resets(fake_redis):
    events = Events()
    await DownloadBreaker(fake_redis, NOW, events).record_failure("e1")
    await DownloadBreaker(fake_redis, NOW, events).record_failure("e2")

    retry_at = NOW + OPEN_FOR + timedelta(hours=1)
    assert await DownloadBreaker(fake_redis, retry_at, events).record_failure("e3") is True
    assert await DownloadBreaker(fake_redis, retry_at, events).open_until() == retry_at + OPEN_FOR
    assert len(events.sent) == 2

    ok = DownloadBreaker(fake_redis, retry_at + OPEN_FOR, events)
    await ok.record_success()
    assert FAILURES_KEY not in fake_redis.data and OPEN_UNTIL_KEY not in fake_redis.data
    assert await ok.record_failure("tek hata") is False


def _settings(tmp_path):
    archive = SimpleNamespace(enabled=True, b2_remote="b2:traffic-archive", download_remote="b2s3:traffic-archive",
                              local_dir=str(tmp_path / "exports"))
    seg = SimpleNamespace(tmp_dir=str(tmp_path / "tmp"), bin_minutes=15, duckdb_threads=2,
                          duckdb_memory_limit="512MB")
    return archive, seg


async def test_b2_fetcher_trips_breaker_then_skips_every_day(fake_redis, tmp_path, monkeypatch):
    archive, seg = _settings(tmp_path)
    events = Events()
    calls = []

    def blocked(arch, *args, **kwargs):
        calls.append(arch.download_remote)
        raise RuntimeError("rclone: Couldn't connect (f003)")

    monkeypatch.setattr("src.segment_forecast.ingest.ingest_from_b2", blocked)
    breaker = DownloadBreaker(fake_redis, NOW, events)
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=object(), now=NOW, breaker=breaker)
    for day in (date(2026, 12, 13), date(2026, 12, 12)):
        assert await fetcher.can_fetch(day)
        await fetcher.fetch(day)
    assert calls == ["b2s3:traffic-archive"] * 2
    assert len(events.sent) == 1

    assert not await fetcher.can_fetch(date(2026, 12, 11))
    next_hour = lw.ArchiveB2Fetcher(fake_redis, archive, seg, object(), NOW + timedelta(hours=1),
                                    breaker=DownloadBreaker(fake_redis, NOW + timedelta(hours=1), events))
    assert not await next_hour.can_fetch(date(2026, 12, 10))


async def test_b2_fetcher_success_resets_breaker(fake_redis, tmp_path, monkeypatch):
    archive, seg = _settings(tmp_path)
    monkeypatch.setattr("src.segment_forecast.ingest.ingest_from_b2",
                        lambda *a, **k: {"days_written": 1, "days_missing": 0, "rows": 10, "missing_hours": {}})
    breaker = DownloadBreaker(fake_redis, NOW)
    await breaker.record_failure("e1")
    await lw.ArchiveB2Fetcher(fake_redis, archive, seg, object(), NOW, breaker=breaker).fetch(date(2026, 12, 13))
    assert FAILURES_KEY not in fake_redis.data


def _local_parquet(tmp_path: Path, day: date, hour: int) -> Path:
    path = (tmp_path / "exports" / "segment_traffic" / f"year={day.year}" / f"month={day.month:02d}"
            / f"day={day.day:02d}" / f"hour={hour:02d}" / f"segment_traffic_{day}_{hour:02d}.parquet")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")
    return path


async def test_local_fetcher_rules(fake_redis, tmp_path):
    archive, seg = _settings(tmp_path)
    fetcher = lw.LocalArchiveFetcher(fake_redis, archive, seg, store=None, now=NOW)
    day = date(2026, 12, 14)
    assert not await fetcher.can_fetch(day)  # yerel dosya yok
    _local_parquet(tmp_path, day, 11)
    assert await fetcher.can_fetch(day)

    today = date(2026, 12, 16)
    _local_parquet(tmp_path, today, 0)
    assert not await fetcher.can_fetch(today)  # gün bitmedi

    await fake_redis.set(lw.LOCAL_TRIED_KEY.format(day=day.isoformat()), "{}")
    assert not await fetcher.can_fetch(day)


async def test_local_fetcher_ingests_from_local_dir_and_marks_day(fake_redis, tmp_path, monkeypatch):
    archive, seg = _settings(tmp_path)
    calls = []

    def fake_ingest_local(root, store, start, end, bin_minutes, overwrite, threads, *, memory_limit, spill_dir):
        calls.append((Path(root), start, end, overwrite, threads, memory_limit))
        Path(spill_dir).mkdir(parents=True, exist_ok=True)
        return {"days_written": 1, "rows": 96, "missing_hours": {}}

    monkeypatch.setattr("src.segment_forecast.ingest.ingest_local", fake_ingest_local)
    day = date(2026, 12, 14)
    await lw.LocalArchiveFetcher(fake_redis, archive, seg, store=object(), now=NOW).fetch(day)
    assert calls == [(tmp_path / "exports", day, day, True, 2, "512MB")]
    key = lw.LOCAL_TRIED_KEY.format(day=day.isoformat())
    assert fake_redis.ttl[key] == int(lw.B2_TRIED_TTL.total_seconds())
    assert not (tmp_path / "tmp" / "segfc_local").exists()


async def test_local_fetcher_error_is_marked_for_retry(fake_redis, tmp_path, monkeypatch):
    archive, seg = _settings(tmp_path)

    def boom(*args, **kwargs):
        raise OSError("bozuk parquet")

    monkeypatch.setattr("src.segment_forecast.ingest.ingest_local", boom)
    day = date(2026, 12, 14)
    await lw.LocalArchiveFetcher(fake_redis, archive, seg, store=object(), now=NOW).fetch(day)
    key = lw.LOCAL_TRIED_KEY.format(day=day.isoformat())
    assert fake_redis.data[key] == "error:OSError"
    assert fake_redis.ttl[key] == int(lw.B2_RETRY_AFTER_ERROR.total_seconds())
