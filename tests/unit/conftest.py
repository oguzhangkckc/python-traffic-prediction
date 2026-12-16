from __future__ import annotations

import fnmatch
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
