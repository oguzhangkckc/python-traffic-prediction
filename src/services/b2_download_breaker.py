"""B2 indirme yolu için devre kesici (Redis'te durum).

Arka arkaya FAILURE_THRESHOLD indirme hatası → yol OPEN_FOR boyunca kapalı + tek warning. Süre
dolunca bir deneme yapılır (yarı açık): başarısızsa hemen yeniden kapanır, başarılıysa sayaç sıfırlanır.
Amaç, engelli bir host'a (BTK, kota) her saat 600 sn takılmamak.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

OPEN_UNTIL_KEY = "b2dl:open_until"
FAILURES_KEY = "b2dl:consecutive_failures"
FAILURE_THRESHOLD = 2
OPEN_FOR = timedelta(hours=24)
STATE_TTL_SECONDS = int((OPEN_FOR + timedelta(days=7)).total_seconds())

NotifyEvent = Callable[[str, str, str], Awaitable[Any]]


def _parse(raw: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(raw) if raw else None
    except ValueError:
        return None


class DownloadBreaker:
    def __init__(self, redis: Any, now: datetime, notify_event: NotifyEvent | None = None) -> None:
        self._redis = redis
        self._now = now
        self._notify = notify_event

    async def open_until(self) -> datetime | None:
        until = _parse(await self._redis.get(OPEN_UNTIL_KEY))
        return until if until is not None and self._now < until else None

    async def is_open(self) -> bool:
        return await self.open_until() is not None

    async def record_success(self) -> None:
        await self._redis.delete(FAILURES_KEY, OPEN_UNTIL_KEY)

    async def record_failure(self, error: str) -> bool:
        """Hata kaydeder; yol bu çağrıyla kapandıysa True."""
        raw = await self._redis.get(FAILURES_KEY)
        failures = (int(raw) if raw and raw.isdigit() else 0) + 1
        if failures < FAILURE_THRESHOLD:
            await self._redis.set(FAILURES_KEY, str(failures), ex=STATE_TTL_SECONDS)
            return False
        until = self._now + OPEN_FOR
        await self._redis.set(OPEN_UNTIL_KEY, until.isoformat(), ex=STATE_TTL_SECONDS)
        # Yarı açık durum: süre dolunca tek bir hata yolu yeniden kapatsın.
        await self._redis.set(FAILURES_KEY, str(FAILURE_THRESHOLD - 1), ex=STATE_TTL_SECONDS)
        logger.warning("B2 indirme yolu %s'e kadar kapatıldı (%d ardışık hata): %s", until.isoformat(), failures, error)
        if self._notify is not None:
            await self._notify(
                "warning", "B2 indirme yolu 24 saat kapatıldı",
                f"Arka arkaya {failures} indirme hatası; backfill B2'yi {OPEN_FOR.total_seconds() / 3600:.0f} "
                f"saat denemeyecek. Son hata: {error[:300]}. Engelli bir alan adı ya da B2 indirme kotası "
                "olabilir; ARCHIVE_DOWNLOAD_REMOTE ve docs/ops.md 'B2 indirme yolu' bölümüne bakın.",
            )
        return True
