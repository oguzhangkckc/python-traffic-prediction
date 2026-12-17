"""Alarm durumu: tekrar bastırma ve düzelme mesajı (Redis'te alert:state:{key}).

Durum, bildirim kanalı olmasa da tutulur; health endpoint'i ve günlük özet açık
alarmları buradan sayar.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from src.infrastructure.notify.base import (
    Level,
    Notifier,
    format_alert,
    format_info,
    format_resolved,
)

logger = logging.getLogger(__name__)

STATE_PREFIX = "alert:state:"
# Değerlendirilmeyi bırakan (ör. registry'den çıkarılan) anahtarlar kendiliğinden silinsin.
STATE_TTL_SECONDS = 7 * 24 * 3600


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AlertManager:
    def __init__(
        self,
        redis: Any,
        notifier: Notifier,
        warning_repeat: timedelta = timedelta(hours=6),
        critical_repeat: timedelta = timedelta(hours=1),
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._redis = redis
        self._notifier = notifier
        self._repeat = {Level.WARNING: warning_repeat, Level.CRITICAL: critical_repeat}
        self._clock = clock

    async def fire(self, key: str, level: Level, title: str, detail: str) -> bool:
        """Koşul sürüyor. Bildirim gönderildiyse True."""
        if level is Level.INFO:
            raise ValueError("fire() yalnızca warning/critical içindir; notify_info kullanın")
        now = self._clock()
        redis_key = STATE_PREFIX + key
        raw = await self._redis.get(redis_key)
        state: dict[str, Any] | None = json.loads(raw) if raw else None

        if state is None:
            state = {"first_seen": now.isoformat(), "last_sent": None}
            should_send = True
        else:
            escalated = level.rank > Level(state["level"]).rank
            last_sent = state.get("last_sent")
            should_send = (
                escalated
                or last_sent is None
                or now - datetime.fromisoformat(last_sent) >= self._repeat[level]
            )
        state.update(level=level.value, title=title, detail=detail, last_seen=now.isoformat())

        sent = False
        if should_send:
            log = logger.critical if level is Level.CRITICAL else logger.warning
            log("ALARM [%s] %s: %s — %s", level.value, key, title, detail)
            first_seen = datetime.fromisoformat(state["first_seen"])
            sent = await self._notifier.send(format_alert(level, title, detail, first_seen))
            if sent:
                state["last_sent"] = now.isoformat()
        await self._redis.set(redis_key, json.dumps(state), ex=STATE_TTL_SECONDS)
        return sent

    async def resolve(self, key: str) -> bool:
        """Koşul düzeldi. Açık bir alarm vardıysa düzelme mesajı gönderir ve durumu siler."""
        redis_key = STATE_PREFIX + key
        raw = await self._redis.get(redis_key)
        if not raw:
            return False
        state = json.loads(raw)
        minutes = (self._clock() - datetime.fromisoformat(state["first_seen"])).total_seconds() / 60
        logger.info("ALARM düzeldi %s: %s (%.0f dk)", key, state.get("title"), minutes)
        sent = await self._notifier.send(format_resolved(state.get("title", key), minutes))
        await self._redis.delete(redis_key)
        return sent

    async def notify_info(self, title: str, detail: str) -> bool:
        """Tekrar bastırması olmayan bilgi mesajı (günlük özet vb.)."""
        return await self._notifier.send(format_info(title, detail))

    async def notify_event(self, level: Level, title: str, detail: str) -> bool:
        """Durumsuz tek seferlik uyarı: tekrar ve düzelme mesajı yok (devre kesici açıldı, kayıp özeti)."""
        log = logger.critical if level is Level.CRITICAL else logger.warning
        log("OLAY [%s] %s — %s", level.value, title, detail)
        if level is Level.INFO:
            return await self.notify_info(title, detail)
        return await self._notifier.send(format_alert(level, title, detail, self._clock()))

    async def open_alerts(self) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        async for redis_key in self._redis.scan_iter(match=STATE_PREFIX + "*"):
            raw = await self._redis.get(redis_key)
            if raw:
                result[redis_key[len(STATE_PREFIX):]] = json.loads(raw)
        return result
