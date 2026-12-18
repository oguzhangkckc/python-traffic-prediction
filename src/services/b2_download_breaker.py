"""B2 indirme yolu için devre kesici (Redis'te durum).

Hata sınıfına göre (src.infrastructure.rclone.classify_*):
- quota: yol bir sonraki 00:00 UTC'ye kadar hemen kapanır (B2 günlük kotaları o an sıfırlanır) + tek
  warning; kota iki sıfırlamadan sonra da sürüyorsa mesaj critical.
- auth: yol OPEN_FOR boyunca hemen kapanır + tek critical (anahtar yenilenmeli).
- network / other: arka arkaya FAILURE_THRESHOLD hata → OPEN_FOR boyunca kapalı + tek warning.
- not_found: yolun sorunu değil (nesne yok), sayılmaz.
Süre dolunca bir deneme yapılır (yarı açık): başarısızsa hemen yeniden kapanır, başarılıysa sayaç sıfırlanır.
Amaç, engelli bir host'a (BTK) ya da dolmuş kotaya her saat 600 sn takılmamak.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from src.infrastructure.rclone import (
    AUTH,
    KIND_LABELS,
    NETWORK,
    NOT_FOUND,
    OTHER,
    QUOTA,
    QUOTA_MESSAGE,
    next_quota_reset,
    quota_resets_since,
)

logger = logging.getLogger(__name__)

OPEN_UNTIL_KEY = "b2dl:open_until"
FAILURES_KEY = "b2dl:consecutive_failures"
REASON_KEY = "b2dl:open_reason"
QUOTA_SINCE_KEY = "b2dl:quota_since"
FAILURE_THRESHOLD = 2
OPEN_FOR = timedelta(hours=24)
QUOTA_CRITICAL_RESETS = 2
STATE_TTL_SECONDS = int((OPEN_FOR + timedelta(days=7)).total_seconds())
KEY_RENEWAL_DOC = "docs/ops.md 'Remote'u container'a ekleme / anahtarı yenileme'"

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

    async def open_reason(self) -> str | None:
        """Yol kapalıysa kapanma sınıfı (quota | auth | network | other)."""
        return await self._redis.get(REASON_KEY) if await self.is_open() else None

    async def record_success(self) -> None:
        await self._redis.delete(FAILURES_KEY, OPEN_UNTIL_KEY, REASON_KEY, QUOTA_SINCE_KEY)

    async def record_failure(self, error: str, kind: str = OTHER) -> bool:
        """Hata kaydeder; yol bu çağrıyla kapandıysa True."""
        if kind == NOT_FOUND:
            return False
        if kind == QUOTA:
            await self._close(next_quota_reset(self._now), QUOTA)
            await self._redis.set(QUOTA_SINCE_KEY, self._now.isoformat(), ex=STATE_TTL_SECONDS, nx=True)
            await self._notify_quota(error)
            return True
        await self._redis.delete(QUOTA_SINCE_KEY)
        if kind == AUTH:
            until = self._now + OPEN_FOR
            await self._close(until, AUTH)
            await self._send(
                "critical", "B2 indirme anahtarı reddedildi",
                f"İndirme remote'u yetki hatası verdi: anahtar geçersiz ya da süresi dolmuş olabilir. Yol "
                f"{until:%Y-%m-%d %H:%M} UTC'ye kadar kapalı. Anahtarı yenile: {KEY_RENEWAL_DOC}. "
                f"Son hata: {error[:300]}",
            )
            return True
        raw = await self._redis.get(FAILURES_KEY)
        failures = (int(raw) if raw and raw.isdigit() else 0) + 1
        if failures < FAILURE_THRESHOLD:
            await self._redis.set(FAILURES_KEY, str(failures), ex=STATE_TTL_SECONDS)
            return False
        await self._close(self._now + OPEN_FOR, kind)
        cause = (
            "Engelli bir alan adı olabilir (BTK)" if kind == NETWORK
            else f"Hata sınıflanamadı ({KIND_LABELS.get(kind, kind)})"
        )
        await self._send(
            "warning", "B2 indirme yolu 24 saat kapatıldı",
            f"Arka arkaya {failures} indirme hatası; backfill ve geri yükleme tatbikatı B2'yi "
            f"{OPEN_FOR.total_seconds() / 3600:.0f} saat denemeyecek. {cause}; ARCHIVE_DOWNLOAD_REMOTE ve "
            f"docs/ops.md 'B2 indirme yolu' bölümüne bakın. Son hata: {error[:300]}",
        )
        return True

    async def _close(self, until: datetime, kind: str) -> None:
        await self._redis.set(OPEN_UNTIL_KEY, until.isoformat(), ex=STATE_TTL_SECONDS)
        await self._redis.set(REASON_KEY, kind, ex=STATE_TTL_SECONDS)
        # Yarı açık durum: süre dolunca tek bir hata yolu yeniden kapatsın.
        await self._redis.set(FAILURES_KEY, str(FAILURE_THRESHOLD - 1), ex=STATE_TTL_SECONDS)
        logger.warning("B2 indirme yolu %s'e kadar kapatıldı (%s)", until.isoformat(), KIND_LABELS.get(kind, kind))

    async def _notify_quota(self, error: str) -> None:
        since = _parse(await self._redis.get(QUOTA_SINCE_KEY)) or self._now
        until = next_quota_reset(self._now)
        if quota_resets_since(since, self._now) >= QUOTA_CRITICAL_RESETS:
            await self._send(
                "critical", "B2 kotası iki sıfırlamadan sonra da dolu",
                f"{since:%Y-%m-%d %H:%M} UTC'den beri indirme kotası dolu; 00:00 UTC sıfırlamaları düzeltmedi. "
                f"B2 panelinde Caps & Alerts'te günlük indirme / Class B sınırına bak. Yol {until:%Y-%m-%d %H:%M} "
                f"UTC'ye kadar kapalı. Son hata: {error[:300]}",
            )
            return
        await self._send(
            "warning", "B2 günlük kotası doldu",
            f"{QUOTA_MESSAGE}. İndirme yolu {until:%Y-%m-%d %H:%M} UTC'ye kadar kapalı; backfill ve geri yükleme "
            f"tatbikatı o zamana kadar B2'yi denemez. Son hata: {error[:300]}",
        )

    async def _send(self, level: str, title: str, detail: str) -> None:
        if self._notify is not None:
            await self._notify(level, title, detail)
