"""Arşiv saat seçimi: en yeni saat önce, başarısızlar artan beklemeyle (head-of-line blocking yok)."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from itertools import pairwise
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from config.settings import ArchiveSettings
from src.scripts.archive.scheduling import HourState, is_due, retry_delay, select_hours

UTC = timezone.utc
H = timedelta(hours=1)
T0 = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(("n", "hours"), [(0, 0), (1, 1), (2, 2), (3, 4), (5, 16), (6, 24), (7, 24), (239, 24)])
def test_retry_delay_doubles_and_caps_at_24h(n, hours):
    assert retry_delay(n) == timedelta(hours=hours)


def test_is_due_respects_backoff_and_finished_states():
    now = T0 + 10 * H
    assert is_due(HourState(T0), now)
    assert is_due(HourState(T0, "pending", 0, now), now)
    assert not is_due(HourState(T0, "failed", 3, now - 3 * H), now)
    assert is_due(HourState(T0, "failed", 3, now - 4 * H), now)
    assert is_due(HourState(T0, "failed", 3, None), now)
    for status in ("verified", "cleaned", "lost"):
        assert not is_due(HourState(T0, status), now)


def test_select_hours_newest_first_then_oldest():
    now = T0 + 20 * H
    states = [HourState(T0 + i * H) for i in range(10)]
    assert select_hours(states, now, 3) == [T0 + 9 * H, T0, T0 + H]
    assert select_hours(states, now, 1) == [T0 + 9 * H]
    assert select_hours(states, now, 0) == []
    assert select_hours([], now, 3) == []


def test_select_hours_skips_backed_off_hours():
    now = T0 + 20 * H
    states = [
        HourState(T0, "failed", 5, now - H),          # 16 sa bekleyecek
        HourState(T0 + H, "failed", 1, now - 2 * H),  # vadesi geldi
        HourState(T0 + 2 * H, "verified"),
        HourState(T0 + 3 * H),
    ]
    assert select_hours(states, now, 3) == [T0 + 3 * H, T0 + H]


async def test_oldest_three_hours_failing_forever_do_not_block_new_hours(fake_archive, monkeypatch):
    from src.services import archive_worker

    stuck = {T0, T0 + H, T0 + 2 * H}
    attempts: dict[datetime, list[datetime]] = defaultdict(list)
    per_run: list[int] = []

    async def fake_archive_one_hour(session, settings, hour):
        attempts[hour].append(fake_archive.now)
        per_run[-1] += 1
        row = await fake_archive.get_or_create_pending(session, "segment_traffic", hour)
        if hour in stuck:
            await fake_archive.mark_failed(session, "segment_traffic", hour, "rclone upload_dir başarısız")
            raise RuntimeError("rclone upload_dir başarısız")
        row.status = "verified"

    async def no_sleep(_seconds):
        return None

    settings = SimpleNamespace(archive=ArchiveSettings(_env_file=None, max_catchup_hours=3, hour_lag=1))
    monkeypatch.setattr("config.settings.get_settings", lambda: settings)
    monkeypatch.setattr("src.infrastructure.database.connection.AsyncSessionLocal", fake_archive.session)
    monkeypatch.setattr("src.scripts.archive.pipeline.archive_one_hour", fake_archive_one_hour)
    monkeypatch.setattr(archive_worker, "_utcnow", lambda: fake_archive.now)
    monkeypatch.setattr(
        archive_worker, "asyncio", SimpleNamespace(sleep=no_sleep, get_event_loop=asyncio.get_event_loop)
    )

    results = []
    for run in range(72):
        fake_archive.now = T0 + (3 + run) * H + timedelta(minutes=10)
        fake_archive.data_hours.update(T0 + i * H for i in range(3 + run))
        per_run.append(0)
        results.append(await archive_worker.archive_segment_traffic({}))

    new_hours = [T0 + i * H for i in range(3, 3 + 71)]
    for hour in new_hours:
        assert fake_archive.status(hour) == "verified"
        assert attempts[hour] == [hour + H + timedelta(minutes=10)], hour

    assert max(per_run) <= 3
    assert results[0] is False and all(results[1:])
    for hour in stuck:
        times = attempts[hour]
        assert len(times) >= 6 and fake_archive.status(hour) == "failed"
        gaps = [b - a for a, b in pairwise(times)]
        assert all(gap >= retry_delay(i + 1) for i, gap in enumerate(gaps)), (hour, gaps)
        assert max(gaps) <= 24 * H + H
    assert [b - a for a, b in pairwise(attempts[T0])][:6] == [
        H, 2 * H, 4 * H, 8 * H, 16 * H, 24 * H,
    ]
