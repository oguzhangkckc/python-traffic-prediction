"""Bin deposu asla kısalmaz: merge_day, backfill fetcher'ları, export onarımı, store-status."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from src.scripts import backfill_location_measurements as cli_backfill
from src.segment_forecast.cli import main as segfc_main
from src.segment_forecast.cli import store_status_lines
from src.segment_forecast.store import BinStore, hour_ranges
from src.services import location_worker as lw
from src.services import segment_forecast_worker as sfw

UTC = timezone.utc
DAY = date(2026, 12, 17)


def _bins(day: date, hours, segs, speed: float) -> pd.DataFrame:
    rows = [
        (pd.Timestamp(datetime(day.year, day.month, day.day, h, 15 * q, tzinfo=UTC)), s, speed)
        for h in hours for q in range(4) for s in segs
    ]
    return pd.DataFrame({
        "bin_start": [r[0] for r in rows],
        "segment_id": np.array([r[1] for r in rows], dtype=np.int32),
        "speed_kmh": np.array([r[2] for r in rows], dtype=np.float32),
        "congestion_class": pd.array([2] * len(rows), dtype="Int8"),
    })


def _table(df: pd.DataFrame) -> pa.Table:
    return pa.Table.from_pandas(df, preserve_index=False)


def _speeds(store: BinStore, day: date) -> dict[tuple[int, pd.Timestamp], float]:
    df = pq.read_table(store.day_path(day)).to_pandas()
    return {(int(r.segment_id), r.bin_start): float(r.speed_kmh) for r in df.itertuples()}


def _write_raw(root: Path, day: date, hour: int, segs, speed: float) -> None:
    p = (root / "segment_traffic" / f"year={day.year}" / f"month={day.month:02d}" / f"day={day.day:02d}"
         / f"hour={hour:02d}" / f"segment_traffic_{day}_{hour:02d}.parquet")
    p.parent.mkdir(parents=True, exist_ok=True)
    stamps = [datetime(day.year, day.month, day.day, hour, 15 * q + 2, tzinfo=UTC) for q in range(4) for _ in segs]
    ids = [s for _ in range(4) for s in segs]
    pq.write_table(pa.table({
        "collected_at": pa.array(stamps, pa.timestamp("us", tz="UTC")),
        "segment_id": pa.array(ids, pa.int32()),
        "speed_kmh": pa.array([speed] * len(ids), pa.float32()),
        "congestion_class": pa.array([3] * len(ids), pa.int16()),
    }), p)


def _settings(tmp_path: Path):
    archive = SimpleNamespace(enabled=True, b2_remote="b2:traffic-archive", download_remote="b2s3:traffic-archive",
                              local_dir=str(tmp_path / "exports"))
    seg = SimpleNamespace(tmp_dir=str(tmp_path / "tmp"), bin_minutes=15, duckdb_threads=1,
                          duckdb_memory_limit="256MB")
    return archive, seg


# ── BinStore ──────────────────────────────────────────────────────────────────

def test_merge_day_keeps_existing_rows_and_never_shrinks(tmp_path):
    store = BinStore(tmp_path / "bins")
    assert store.day_hours(DAY) == set() and store.day_rows(DAY) == 0
    store.write_day(DAY, _table(_bins(DAY, range(24), [1, 2], 50.0)))
    before = _speeds(store, DAY)

    added = store.merge_day(DAY, _table(_bins(DAY, range(13, 24), [1, 2, 3], 10.0)))
    assert added == 11 * 4                      # yalnız yeni segment 3'ün bin'leri
    after = _speeds(store, DAY)
    assert len(after) == len(before) + added
    assert all(after[k] == v for k, v in before.items())   # çakışmada mevcut satır kalır
    assert store.day_hours(DAY) == set(range(24))
    assert store.merge_day(DAY, _table(_bins(DAY, range(13, 24), [1, 2, 3], 10.0))) == 0

    other = date(2026, 12, 18)
    assert store.merge_day(other, _table(_bins(other, [5], [1], 40.0))) == 4   # gün yoksa yazar
    assert store.day_hours(other) == {5}


def test_hour_ranges():
    assert hour_ranges([0, 1, 2, 5, 7, 8]) == "00–02, 05, 07–08"
    assert hour_ranges(set()) == ""


# ── ingest + fetcher'lar ─────────────────────────────────────────────────────

async def test_partial_local_fetch_into_full_store_day_unions_hours(fake_redis, tmp_path):
    archive, seg = _settings(tmp_path)
    store = BinStore(tmp_path / "bins")
    store.write_day(DAY, _table(_bins(DAY, range(24), [1, 2], 50.0)))
    before = _speeds(store, DAY)
    for h in range(13, 24):                     # Faz 4a'dan beri yerel kopya: günün yalnız bir kısmı
        _write_raw(Path(archive.local_dir), DAY, h, [1, 2, 3], 10.0)

    now = datetime(2026, 12, 18, 5, tzinfo=UTC)
    await lw.LocalArchiveFetcher(fake_redis, archive, seg, store, now).fetch(DAY)
    after = _speeds(store, DAY)
    assert len(after) == len(before) + 11 * 4
    assert all(after[k] == v for k, v in before.items())
    assert store.day_hours(DAY) == set(range(24))


async def test_local_fetch_completes_store_day_that_lost_hours(fake_redis, tmp_path):
    archive, seg = _settings(tmp_path)
    store = BinStore(tmp_path / "bins")
    store.write_day(DAY, _table(_bins(DAY, range(13, 24), [1, 2], 50.0)))    # prod'daki 12-17
    for h in range(24):
        _write_raw(Path(archive.local_dir), DAY, h, [1, 2], 10.0)

    fetcher = lw.LocalArchiveFetcher(fake_redis, archive, seg, store, datetime(2026, 12, 18, 5, tzinfo=UTC))
    assert await fetcher.can_fetch(DAY, {0, 1})
    await fetcher.fetch(DAY)
    speeds = _speeds(store, DAY)
    assert store.day_hours(DAY) == set(range(24)) and len(speeds) == 24 * 4 * 2
    assert speeds[(1, pd.Timestamp("2026-12-17T13:00Z"))] == 50.0
    assert speeds[(1, pd.Timestamp("2026-12-17T00:00Z"))] == 10.0


async def test_cli_fetchers_never_write_today_or_unsettled_day(tmp_path):
    archive, seg = _settings(tmp_path)
    settings = SimpleNamespace(archive=archive, segment_forecast=seg)
    store = BinStore(tmp_path / "bins")
    today, yesterday = date(2026, 12, 18), date(2026, 12, 17)
    for d in (today, yesterday):
        _write_raw(Path(archive.local_dir), d, 0, [1], 30.0)

    early = datetime(2026, 12, 18, 1, 30, tzinfo=UTC)          # dün bitti ama 2 sa pay dolmadı
    local = cli_backfill._CliLocalFetcher(settings, store, early)
    b2 = cli_backfill._CliB2Fetcher(settings, store, early)
    for fetcher in (local, b2):
        assert not await fetcher.can_fetch(today, {0})
        assert not await fetcher.can_fetch(yesterday, {0})

    later = datetime(2026, 12, 18, 6, tzinfo=UTC)
    assert await cli_backfill._CliLocalFetcher(settings, store, later).can_fetch(yesterday, {0})
    assert await cli_backfill._CliB2Fetcher(settings, store, later).can_fetch(yesterday, {0})
    assert not await cli_backfill._CliLocalFetcher(settings, store, later).can_fetch(today, {0})
    assert not store.days()


# ── export_daily_segment_bins ─────────────────────────────────────────────────

class _Db15m:
    def __init__(self, frame: pd.DataFrame) -> None:
        self.frame = frame
        self.fetches: list[tuple[datetime, datetime]] = []

    async def hours(self, lo, hi):
        bs = self.frame["bin_start"]
        return {t.floor("h").to_pydatetime() for t in bs[(bs >= lo) & (bs < hi)]}

    async def fetch(self, lo, hi):
        self.fetches.append((lo, hi))
        bs = self.frame["bin_start"]
        return self.frame[(bs >= lo) & (bs < hi)].reset_index(drop=True)


def _patch_export(monkeypatch, tmp_path, frame) -> tuple[BinStore, _Db15m]:
    db = _Db15m(frame)
    monkeypatch.setattr(sfw, "_settings", lambda: SimpleNamespace(bins_dir=str(tmp_path / "bins")))
    monkeypatch.setattr(sfw, "_utcnow", lambda: datetime(2026, 12, 19, 0, 40, tzinfo=UTC))
    monkeypatch.setattr(sfw, "_db_bin_hours", db.hours)
    monkeypatch.setattr(sfw, "_fetch_bins_db", db.fetch)
    return BinStore(tmp_path / "bins"), db


async def test_export_completes_partial_store_day_from_15m(monkeypatch, tmp_path):
    d18 = date(2026, 12, 18)
    frame = pd.concat([_bins(DAY, range(24), [1, 2], 70.0), _bins(d18, range(24), [1, 2], 70.0),
                       _bins(date(2026, 12, 19), [0], [1, 2], 70.0)], ignore_index=True)
    store, db = _patch_export(monkeypatch, tmp_path, frame)
    store.write_day(DAY, _table(_bins(DAY, range(13, 24), [1, 2], 50.0)))      # yerel kopyayla ezilmiş
    store.write_day(d18, _table(_bins(d18, range(7), [1, 2], 50.0)))           # CLI'ın yazdığı "bugün"

    assert await sfw.export_daily_segment_bins({}) == ["2026-12-17", "2026-12-18"]
    assert store.day_hours(DAY) == set(range(24)) and store.day_hours(d18) == set(range(24))
    assert db.fetches == [
        (datetime(2026, 12, 17, tzinfo=UTC), datetime(2026, 12, 17, 13, tzinfo=UTC)),
        (datetime(2026, 12, 18, 7, tzinfo=UTC), datetime(2026, 12, 19, tzinfo=UTC)),
    ]
    speeds = _speeds(store, DAY)
    assert speeds[(1, pd.Timestamp("2026-12-17T13:00Z"))] == 50.0      # depodaki saat korunur
    assert speeds[(1, pd.Timestamp("2026-12-17T00:00Z"))] == 70.0
    assert not store.has_day(date(2026, 12, 19))                        # bugün yazılmaz

    assert await sfw.export_daily_segment_bins({}) == []                # tam günde no-op
    assert len(db.fetches) == 2


async def test_export_full_day_is_noop_and_missing_day_is_written(monkeypatch, tmp_path):
    d16 = date(2026, 12, 16)
    frame = pd.concat([_bins(DAY, range(24), [1], 70.0), _bins(d16, range(24), [1], 70.0)], ignore_index=True)
    store, db = _patch_export(monkeypatch, tmp_path, frame)
    store.write_day(DAY, _table(_bins(DAY, range(24), [1], 50.0)))
    rows = store.day_rows(DAY)

    assert await sfw.export_daily_segment_bins({}) == ["2026-12-16"]
    assert db.fetches == [(datetime(2026, 12, 16, tzinfo=UTC), datetime(2026, 12, 17, tzinfo=UTC))]
    assert store.day_rows(DAY) == rows and store.day_hours(d16) == set(range(24))


# ── store-status ──────────────────────────────────────────────────────────────

def test_store_status_marks_missing_hours(tmp_path, capsys):
    store = BinStore(tmp_path / "bins")
    store.write_day(date(2026, 12, 15), _table(_bins(date(2026, 12, 15), range(24), [1], 50.0)))
    store.write_day(DAY, _table(_bins(DAY, range(13, 24), [1, 2], 50.0)))
    lines = store_status_lines(store, date(2026, 12, 15), date(2026, 12, 18), today=date(2026, 12, 18))
    assert lines[1].split() == ["2026-12-15", "24/24", "96"]
    assert lines[2].split() == ["2026-12-16", "-", "-", "YOK"]
    assert lines[3].split() == ["2026-12-17", "11/24", "88", "EKSİK", "00–12"]
    assert lines[4].endswith("YOK (bugün)")
    assert lines[-1] == "özet: 4 gün (2026-12-15 → 2026-12-18): 1 tam, 1 eksik saatli, 2 yok"

    only = store_status_lines(store, date(2026, 12, 15), date(2026, 12, 17), date(2026, 12, 18), incomplete_only=True)
    assert [ln.split()[0] for ln in only[1:-1]] == ["2026-12-16", "2026-12-17"]

    segfc_main(["store-status", "--store", str(tmp_path / "bins"), "--incomplete"])
    out = capsys.readouterr().out
    assert "EKSİK 00–12" in out
    assert not any(ln.startswith("2026-12-15") for ln in out.splitlines())   # tam gün listelenmez


def test_day_settled_rule():
    from src.services.location_measurements import day_settled

    assert not day_settled(DAY, datetime(2026, 12, 18, 1, 59, tzinfo=UTC))
    assert day_settled(DAY, datetime(2026, 12, 18, 2, 0, tzinfo=UTC))
    assert not day_settled(DAY, datetime(2026, 12, 17, 23, tzinfo=UTC) + timedelta(minutes=30))
