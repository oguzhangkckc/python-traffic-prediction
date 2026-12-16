"""collect_segment_traffic başarısızlığı False ile bildirir ve TKM metriklerini yazar (ağ/DB yok)."""

from __future__ import annotations

from datetime import datetime

import pytest

from src.data.collectors import segment_collector
from src.data.collectors.segment_collector import SegmentCollector, SegmentDataResponse, SegmentRecord
from src.services import segment_worker
from src.services.tkm_metrics import LAST_COLLECTED_KEY, LAST_COUNT_KEY, LAST_SKIPPED_KEY


def test_parser_counts_skipped_records():
    raw = {
        "Date": "2026-12-16T12:00:00",
        "Data": [{"S": 1, "V": 50, "C": 2}, {"V": 30}, {"S": "x"}, {"S": 2, "V": None, "C": None}],
    }
    parsed = SegmentCollector()._parse_segment_data(raw)
    assert [r.segment_id for r in parsed.records] == [1, 2]
    assert parsed.skipped == 2
    assert parsed.data_date == datetime(2026, 12, 16, 12, 0)


class _Session:
    def __init__(self) -> None:
        self.committed = self.rolled_back = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True


@pytest.fixture
def wired(monkeypatch, fake_redis):
    state = {"response": None, "fetch_error": None, "db_error": None, "session": _Session()}

    class FakeCollector:
        def __init__(self, **kwargs):
            pass

        async def fetch_segment_data(self):
            if state["fetch_error"]:
                raise state["fetch_error"]
            return state["response"]

    class FakeRepo:
        def __init__(self, session):
            pass

        async def save_segment_batch(self, response, collected_at):
            if state["db_error"]:
                raise state["db_error"]
            return len(response.records)

    async def get_redis():
        return fake_redis

    from src.data.repositories import segment_repository
    from src.infrastructure.cache import redis_manager
    from src.infrastructure.database import connection

    monkeypatch.setattr(segment_collector, "SegmentCollector", FakeCollector)
    monkeypatch.setattr(segment_repository, "SegmentRepository", FakeRepo)
    monkeypatch.setattr(connection, "AsyncSessionLocal", lambda: state["session"])
    monkeypatch.setattr(redis_manager, "get_redis", get_redis)
    return state


def _response(n: int, skipped: int = 0) -> SegmentDataResponse:
    records = [SegmentRecord(segment_id=i, speed_kmh=40.0, congestion_class=2, data_type=None, data_time=None)
               for i in range(n)]
    return SegmentDataResponse(data_date=datetime(2026, 12, 16, 12, 0), records=records, skipped=skipped)


async def test_success_returns_true_and_records_metrics(wired, fake_redis):
    wired["response"] = _response(3, skipped=1)
    assert await segment_worker.collect_segment_traffic({}) is True
    assert wired["session"].committed
    assert fake_redis.data[LAST_COUNT_KEY] == "3" and fake_redis.data[LAST_SKIPPED_KEY] == "1"
    assert LAST_COLLECTED_KEY in fake_redis.data


async def test_fetch_error_returns_false(wired, fake_redis):
    wired["fetch_error"] = ConnectionError("tkm down")
    assert await segment_worker.collect_segment_traffic({}) is False
    assert LAST_COUNT_KEY not in fake_redis.data


async def test_empty_response_returns_false_without_refreshing_freshness(wired, fake_redis):
    wired["response"] = _response(0, skipped=12000)
    assert await segment_worker.collect_segment_traffic({}) is False
    assert fake_redis.data[LAST_SKIPPED_KEY] == "12000"
    assert LAST_COLLECTED_KEY not in fake_redis.data


async def test_db_error_returns_false(wired, fake_redis):
    wired["response"] = _response(2)
    wired["db_error"] = RuntimeError("disk full")
    assert await segment_worker.collect_segment_traffic({}) is False
    assert wired["session"].rolled_back
    assert LAST_COLLECTED_KEY not in fake_redis.data


async def test_redis_failure_does_not_fail_collection(wired, fake_redis):
    wired["response"] = _response(2)
    fake_redis.fail = True
    assert await segment_worker.collect_segment_traffic({}) is True
