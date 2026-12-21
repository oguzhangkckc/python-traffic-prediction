"""B2 indirme devre kesici ve backfill'in yerel arşiv / B2 getiricileriyle kullanımı."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pyarrow as pa

from src.segment_forecast.store import BinStore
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


class _EmptyStore:
    def day_hours(self, day):
        return set()


def _all_hours_listed(monkeypatch):
    monkeypatch.setattr("src.infrastructure.rclone.list_paths", lambda *a, **k: [
        f"hour={h:02d}/segment_traffic_x_{h:02d}.parquet" for h in range(24)])


async def test_b2_fetcher_trips_breaker_then_skips_every_day(fake_redis, tmp_path, monkeypatch):
    from src.infrastructure.rclone import RcloneError

    archive, seg = _settings(tmp_path)
    events = Events()
    calls = []

    def blocked(arch, *args, **kwargs):
        calls.append(arch.download_remote)
        raise RcloneError("rclone copy başarısız (exit 1): Couldn't connect", 1, "dial tcp: i/o timeout (f003)")

    _all_hours_listed(monkeypatch)
    monkeypatch.setattr("src.segment_forecast.ingest.ingest_from_b2", blocked)
    breaker = DownloadBreaker(fake_redis, NOW, events)
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=_EmptyStore(), now=NOW, breaker=breaker)
    for day in (date(2026, 12, 13), date(2026, 12, 12)):
        assert await fetcher.can_fetch(day, {0})
        await fetcher.fetch(day)
    assert calls == ["b2s3:traffic-archive"] * 2
    assert len(events.sent) == 1

    assert not await fetcher.can_fetch(date(2026, 12, 11), {0})
    next_hour = lw.ArchiveB2Fetcher(fake_redis, archive, seg, _EmptyStore(), NOW + timedelta(hours=1),
                                    breaker=DownloadBreaker(fake_redis, NOW + timedelta(hours=1), events))
    assert not await next_hour.can_fetch(date(2026, 12, 10), {0})


async def test_processing_errors_never_trip_the_breaker(fake_redis, tmp_path, monkeypatch):
    archive, seg = _settings(tmp_path)
    events = Events()

    def broken_ingest(*args, **kwargs):
        raise TimeoutError("_ssl.c:1001: The handshake operation timed out")

    _all_hours_listed(monkeypatch)
    monkeypatch.setattr("src.segment_forecast.ingest.ingest_from_b2", broken_ingest)
    breaker = DownloadBreaker(fake_redis, NOW, events)
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=_EmptyStore(), now=NOW, breaker=breaker,
                                  notify=events)
    for day in (date(2026, 12, 13), date(2026, 12, 12), date(2026, 12, 11)):
        assert await fetcher.can_fetch(day, {0})
        await fetcher.fetch(day)
    assert not await breaker.is_open() and FAILURES_KEY not in fake_redis.data
    assert [title for _, title, _ in events.sent] == [lw.INGEST_ERROR_TITLE] * 3


async def test_duckdb_out_of_memory_is_reported_as_memory_and_never_trips_the_breaker(
    fake_redis, tmp_path, monkeypatch
):
    """Pi 2026-12-20: tam gün tek sorguda aggregate_files → duckdb.OutOfMemoryException (ağ hatası değil)."""
    import duckdb

    archive, seg = _settings(tmp_path)
    events = Events()

    def oom_ingest(*args, **kwargs):
        try:
            raise duckdb.OutOfMemoryException("could not allocate block of size 256.0 KiB (488.5 MiB/488.2 MiB used)")
        except duckdb.OutOfMemoryException as exc:
            raise RuntimeError("ingest_local başarısız") from exc

    _all_hours_listed(monkeypatch)
    monkeypatch.setattr("src.segment_forecast.ingest.ingest_from_b2", oom_ingest)
    breaker = DownloadBreaker(fake_redis, NOW, events)
    fetcher = lw.ArchiveB2Fetcher(fake_redis, archive, seg, store=_EmptyStore(), now=NOW, breaker=breaker,
                                  notify=events)
    for day in (date(2026, 12, 13), date(2026, 12, 12), date(2026, 12, 11)):
        assert await fetcher.can_fetch(day, {0})
        await fetcher.fetch(day)

    assert not await breaker.is_open() and FAILURES_KEY not in fake_redis.data
    assert [(level, title) for level, title, _ in events.sent] == [("warning", lw.INGEST_ERROR_TITLE)] * 3
    detail = events.sent[0][2]
    assert "Hata (bellek)" in detail and "DuckDB bellek sınırı" in detail and "Hata (ağ)" not in detail
    assert fake_redis.data[lw.B2_TRIED_KEY.format(day="2026-12-13")] == "error:RuntimeError"
    assert lw._is_duckdb_oom(duckdb.OutOfMemoryException("x")) and not lw._is_duckdb_oom(TimeoutError("x"))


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


def _store_with_hours(tmp_path: Path, day: date, hours) -> BinStore:
    store = BinStore(tmp_path / "bins")
    times = [pd.Timestamp(datetime(day.year, day.month, day.day, h, tzinfo=UTC)) for h in hours]
    store.write_day(day, pa.Table.from_pandas(pd.DataFrame({
        "bin_start": times, "segment_id": np.int32(1), "speed_kmh": np.float32(50.0),
    }), preserve_index=False))
    return store


async def test_local_fetcher_rules(fake_redis, tmp_path):
    archive, seg = _settings(tmp_path)
    day = date(2026, 12, 14)
    store = _store_with_hours(tmp_path, day, range(24))
    fetcher = lw.LocalArchiveFetcher(fake_redis, archive, seg, store=store, now=NOW)
    assert not await fetcher.can_fetch(day, {11})  # yerel dosya yok
    _local_parquet(tmp_path, day, 11)
    # yerel saatler depo saatlerinin alt kümesi: yerel kopya bir şey ekleyemez, fetch yok
    assert not await fetcher.can_fetch(day, {11})

    partial = date(2026, 12, 13)
    store_partial = _store_with_hours(tmp_path, partial, range(13, 24))
    fetcher = lw.LocalArchiveFetcher(fake_redis, archive, seg, store=store_partial, now=NOW)
    for h in (2, 20):
        _local_parquet(tmp_path, partial, h)
    assert await fetcher.can_fetch(partial, {2, 3})
    assert not await fetcher.can_fetch(partial, {3, 4})   # 02 yerelde var ama eksik değil
    assert not await fetcher.can_fetch(partial, {20})     # 20 zaten depoda

    today = date(2026, 12, 16)
    _local_parquet(tmp_path, today, 0)
    assert not await fetcher.can_fetch(today, {0})  # gün bitmedi

    await fake_redis.set(lw.LOCAL_TRIED_KEY.format(day=partial.isoformat()), "{}")
    assert not await fetcher.can_fetch(partial, {2})


async def test_local_fetcher_ingests_from_local_dir_and_marks_day(fake_redis, tmp_path, monkeypatch):
    archive, seg = _settings(tmp_path)
    calls = []

    def fake_ingest_local(root, store, start, end, bin_minutes, overwrite, threads, *, memory_limit, spill_dir, merge):
        calls.append((Path(root), start, end, overwrite, merge, threads, memory_limit))
        Path(spill_dir).mkdir(parents=True, exist_ok=True)
        return {"days_written": 1, "rows": 96, "missing_hours": {}}

    monkeypatch.setattr("src.segment_forecast.ingest.ingest_local", fake_ingest_local)
    day = date(2026, 12, 14)
    await lw.LocalArchiveFetcher(fake_redis, archive, seg, store=object(), now=NOW).fetch(day)
    assert calls == [(tmp_path / "exports", day, day, False, True, 2, "512MB")]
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
