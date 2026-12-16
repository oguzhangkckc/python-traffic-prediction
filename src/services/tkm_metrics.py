"""collect_segment_traffic'in her turda Redis'e yazdığı TKM metrikleri.

  tkm:last_count / tkm:last_skipped   son turda parse edilen / atlanan kayıt
  tkm:last_collected_at               son başarılı kaydın zamanı (health data_age)
  tkm:counts                          zset, son 24 saatte kaydedilen turların kayıt sayıları
  tkm:data_date / tkm:data_date_changed_at   API'nin Date alanı ve en son değiştiği an
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

LAST_COUNT_KEY = "tkm:last_count"
LAST_SKIPPED_KEY = "tkm:last_skipped"
LAST_COLLECTED_KEY = "tkm:last_collected_at"
COUNTS_KEY = "tkm:counts"
DATA_DATE_KEY = "tkm:data_date"
DATA_DATE_CHANGED_KEY = "tkm:data_date_changed_at"

WINDOW = timedelta(hours=24)
TTL_SECONDS = 2 * 24 * 3600


async def record_collection(
    redis: Any,
    count: int,
    skipped: int,
    data_date: datetime | None,
    now: datetime | None = None,
    saved: bool = True,
) -> None:
    now = now or datetime.now(timezone.utc)
    epoch = now.timestamp()
    await redis.set(LAST_COUNT_KEY, count, ex=TTL_SECONDS)
    await redis.set(LAST_SKIPPED_KEY, skipped, ex=TTL_SECONDS)
    if saved:
        # Yalnız kaydedilen turlar: boş yanıtlar kapsama oranını şişirip medyanı düşürmesin.
        await redis.set(LAST_COLLECTED_KEY, now.isoformat(), ex=TTL_SECONDS)
        await redis.zadd(COUNTS_KEY, {f"{epoch:.0f}:{count}": epoch})
        await redis.zremrangebyscore(COUNTS_KEY, "-inf", epoch - WINDOW.total_seconds())
        await redis.expire(COUNTS_KEY, TTL_SECONDS)

    current = data_date.isoformat() if data_date else None
    previous = await redis.get(DATA_DATE_KEY)
    if current and current != previous:
        await redis.set(DATA_DATE_KEY, current, ex=TTL_SECONDS)
        await redis.set(DATA_DATE_CHANGED_KEY, now.isoformat(), ex=TTL_SECONDS)
    elif not await redis.get(DATA_DATE_CHANGED_KEY):
        await redis.set(DATA_DATE_CHANGED_KEY, now.isoformat(), ex=TTL_SECONDS)


@dataclass(frozen=True)
class TkmSnapshot:
    last_count: int | None
    last_skipped: int | None
    last_collected_at: datetime | None
    counts_24h: list[int]
    data_date_changed_at: datetime | None

    @property
    def median_24h(self) -> float | None:
        return statistics.median(self.counts_24h) if self.counts_24h else None


def _dt(raw: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _int(raw: str | None) -> int | None:
    try:
        return int(raw) if raw is not None else None
    except ValueError:
        return None


async def read_snapshot(redis: Any, now: datetime | None = None) -> TkmSnapshot:
    now = now or datetime.now(timezone.utc)
    members = await redis.zrangebyscore(
        COUNTS_KEY, now.timestamp() - WINDOW.total_seconds(), "+inf"
    )
    counts = [int(m.rsplit(":", 1)[1]) for m in members]
    return TkmSnapshot(
        last_count=_int(await redis.get(LAST_COUNT_KEY)),
        last_skipped=_int(await redis.get(LAST_SKIPPED_KEY)),
        last_collected_at=_dt(await redis.get(LAST_COLLECTED_KEY)),
        counts_24h=counts,
        data_date_changed_at=_dt(await redis.get(DATA_DATE_CHANGED_KEY)),
    )
