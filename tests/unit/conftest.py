from __future__ import annotations

import fnmatch
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest


class FakeRedis:
    """redis.asyncio (decode_responses=True) davranışının testlerde kullanılan alt kümesi."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.ttl: dict[str, int] = {}
        self.fail = False

    def _check(self) -> None:
        if self.fail:
            raise ConnectionError("redis down")

    async def get(self, key: str) -> str | None:
        self._check()
        value = self.data.get(key)
        return value if isinstance(value, str) else None

    async def set(self, key: str, value: Any, ex: int | None = None, nx: bool = False) -> bool | None:
        self._check()
        if nx and key in self.data:
            return None
        self.data[key] = str(value)
        if ex is not None:
            self.ttl[key] = ex
        return True

    async def setex(self, key: str, seconds: int, value: Any) -> bool | None:
        return await self.set(key, value, ex=seconds)

    async def hget(self, key: str, field: str) -> str | None:
        self._check()
        value = self.data.get(key)
        return value.get(field) if isinstance(value, dict) else None

    async def info(self, section: str | None = None) -> dict:
        self._check()
        return dict(self.data.get("__info__", {}))

    async def exists(self, *keys: str) -> int:
        self._check()
        return sum(key in self.data for key in keys)

    async def mget(self, *keys: Any) -> list[str | None]:
        self._check()
        flat = list(keys[0]) if len(keys) == 1 and isinstance(keys[0], (list, tuple)) else list(keys)
        return [await self.get(k) for k in flat]

    async def delete(self, *keys: str) -> int:
        self._check()
        removed = 0
        for key in keys:
            removed += self.data.pop(key, None) is not None
            self.ttl.pop(key, None)
        return removed

    async def expire(self, key: str, seconds: int) -> bool:
        self._check()
        self.ttl[key] = seconds
        return key in self.data

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        self._check()
        zset = self.data.setdefault(key, {})
        added = sum(member not in zset for member in mapping)
        zset.update(mapping)
        return added

    @staticmethod
    def _bound(value: Any) -> float:
        return float(value)  # "-inf" / "+inf" float() ile çözülür

    async def zremrangebyscore(self, key: str, low: Any, high: Any) -> int:
        self._check()
        zset = self.data.get(key, {})
        drop = [m for m, s in zset.items() if self._bound(low) <= s <= self._bound(high)]
        for member in drop:
            del zset[member]
        return len(drop)

    async def zrangebyscore(self, key: str, low: Any, high: Any) -> list[str]:
        self._check()
        zset = self.data.get(key, {})
        items = sorted(zset.items(), key=lambda item: item[1])
        return [m for m, s in items if self._bound(low) <= s <= self._bound(high)]

    async def scan_iter(self, match: str = "*"):
        self._check()
        for key in list(self.data):
            if fnmatch.fnmatchcase(key, match):
                yield key


@pytest.fixture
def fake_redis() -> FakeRedis:
    return FakeRedis()


class RecordingNotifier:
    def __init__(self, result: bool = True) -> None:
        self.sent: list[str] = []
        self.result = result

    async def send(self, text: str) -> bool:
        self.sent.append(text)
        return self.result


@pytest.fixture
def notifier() -> RecordingNotifier:
    return RecordingNotifier()


@pytest.fixture
def notifier_cls() -> type[RecordingNotifier]:
    return RecordingNotifier


class FakeArchiveSession:
    """AsyncSession yerine: transaction modellemez; yalnız backstop'un satır DELETE'ini tanır."""

    def __init__(self, store: FakeArchiveState) -> None:
        self.store = store

    async def __aenter__(self) -> FakeArchiveSession:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    def begin(self) -> FakeArchiveSession:
        return self

    async def commit(self) -> None:
        self.store.commits += 1

    async def rollback(self) -> None:
        pass

    async def flush(self) -> None:
        pass

    async def execute(self, statement: Any, params: dict | None = None) -> Any:
        sql = str(statement)
        if not sql.startswith("DELETE FROM segment_traffic"):
            raise AssertionError(f"beklenmeyen SQL: {sql}")
        hour = params["lo"]
        had = hour in self.store.data_hours
        self.store.data_hours.discard(hour)
        self.store.deleted.append(hour)
        return SimpleNamespace(rowcount=100 if had else 0)


class FakeArchiveState:
    """src.scripts.archive.state'in async API'sinin bellek içi karşılığı (archive_state + veri saatleri)."""

    API = (
        "get", "get_or_create_pending", "mark_exported", "mark_uploaded", "mark_verified", "mark_cleaned",
        "mark_failed", "mark_attempt", "mark_lost", "list_states", "list_unfinished", "oldest_data_hour",
        "hour_has_rows",
    )

    def __init__(self) -> None:
        self.rows: dict[datetime, SimpleNamespace] = {}
        self.data_hours: set[datetime] = set()
        self.deleted: list[datetime] = []
        self.commits = 0
        self.now = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)

    def session(self) -> FakeArchiveSession:
        return FakeArchiveSession(self)

    def add_row(self, hour: datetime, status: str = "pending", **fields: Any) -> SimpleNamespace:
        row = SimpleNamespace(
            table_name="segment_traffic", hour_bucket=hour, status=status, retry_count=0, row_count=None,
            file_size_bytes=None, sha256=None, b2_path=None, error=None, last_attempt_at=None,
            exported_at=None, uploaded_at=None, verified_at=None, cleaned_at=None,
        )
        for key, value in fields.items():
            setattr(row, key, value)
        self.rows[hour] = row
        return row

    def status(self, hour: datetime) -> str | None:
        row = self.rows.get(hour)
        return row.status if row else None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.scripts.archive import state

        for name in self.API:
            monkeypatch.setattr(state, name, getattr(self, name))

    def _require(self, hour: datetime) -> SimpleNamespace:
        if hour not in self.rows:
            raise RuntimeError(f"archive_state kaydı yok: {hour.isoformat()}")
        return self.rows[hour]

    async def get(self, session, table, hour):
        return self.rows.get(hour)

    async def get_or_create_pending(self, session, table, hour):
        return self.rows.get(hour) or self.add_row(hour)

    async def mark_exported(self, session, table, hour, row_count, file_size_bytes, sha256):
        row = self._require(hour)
        row.status, row.row_count, row.file_size_bytes, row.sha256 = "exported", row_count, file_size_bytes, sha256
        row.error = None

    async def mark_uploaded(self, session, table, hour, b2_path):
        row = self._require(hour)
        row.status, row.b2_path = "uploaded", b2_path

    async def mark_verified(self, session, table, hour):
        self._require(hour).status = "verified"

    async def mark_cleaned(self, session, table, hour):
        self._require(hour).status = "cleaned"

    async def mark_failed(self, session, table, hour, error, *, count_retry=True):
        row = self.rows.get(hour)
        if row is None:
            row = self.add_row(hour, "failed")
        else:
            row.status = "failed"
            if count_retry:
                row.retry_count = (row.retry_count or 0) + 1
        row.error, row.last_attempt_at = error[:2000], self.now

    async def mark_attempt(self, session, table, hour):
        self._require(hour).last_attempt_at = self.now

    async def mark_lost(self, session, table, hour, reason):
        row = self._require(hour)
        row.status, row.error, row.last_attempt_at = "lost", reason, self.now

    async def list_states(self, session, table, lo, hi):
        return {h: r for h, r in self.rows.items() if lo <= h <= hi}

    async def list_unfinished(self, session, table, before):
        from src.scripts.archive.state import UNFINISHED

        return [self.rows[h] for h in sorted(self.rows) if h < before and self.rows[h].status in UNFINISHED]

    async def oldest_data_hour(self, session, table, before):
        return min((h for h in self.data_hours if h < before), default=None)

    async def hour_has_rows(self, session, table, hour):
        return hour in self.data_hours


@pytest.fixture
def fake_archive(monkeypatch: pytest.MonkeyPatch) -> FakeArchiveState:
    store = FakeArchiveState()
    store.install(monkeypatch)
    return store
