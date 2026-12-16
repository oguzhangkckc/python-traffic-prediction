"""Bildirim kanalı arayüzü, seviyeler ve mesaj formatı."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from datetime import datetime
from enum import Enum
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ISTANBUL = ZoneInfo("Europe/Istanbul")
# Telegram tek mesajı 4096 karakterle sınırlar; başlık + zaman için pay bırakılır.
_MAX_DETAIL_CHARS = 3500


class Level(str, Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return {"info": 0, "warning": 1, "critical": 2}[self.value]


_EMOJI = {Level.INFO: "ℹ️", Level.WARNING: "⚠️", Level.CRITICAL: "🚨"}


def istanbul_time(ts: datetime) -> str:
    return ts.astimezone(ISTANBUL).strftime("%d.%m.%Y %H:%M")


def _clip(text: str) -> str:
    return text if len(text) <= _MAX_DETAIL_CHARS else text[:_MAX_DETAIL_CHARS] + "…"


def format_alert(level: Level, title: str, detail: str, first_seen: datetime) -> str:
    return (
        f"{_EMOJI[level]} {level.value.upper()}: {title}\n"
        f"{_clip(detail)}\n"
        f"İlk görülme: {istanbul_time(first_seen)} (İstanbul)"
    )


def format_resolved(title: str, duration_minutes: float) -> str:
    return f"✅ Düzeldi: {title} (süre: {duration_minutes:.0f} dk)"


def format_info(title: str, detail: str) -> str:
    return f"{_EMOJI[Level.INFO]} {title}\n{_clip(detail)}"


class Notifier(ABC):
    """Tek bir bildirim kanalı. send() hata fırlatmaz; başarıyı bool döner."""

    name: str = "notifier"

    @abstractmethod
    async def send(self, text: str) -> bool: ...


class NoopNotifier(Notifier):
    """Kanal tanımlı değilken ya da NOTIFY_ENABLED=false iken kullanılır."""

    name = "noop"

    async def send(self, text: str) -> bool:
        logger.debug("noop bildirim: %s", text.splitlines()[0] if text else "")
        return True


class CompositeNotifier(Notifier):
    """Mesajı tüm kanallara yollar; en az biri başarılıysa başarılı sayılır."""

    name = "composite"

    def __init__(self, channels: list[Notifier]) -> None:
        self.channels = channels

    async def send(self, text: str) -> bool:
        results = []
        for channel in self.channels:
            try:
                results.append(await channel.send(text))
            except Exception as exc:
                logger.error("bildirim kanalı %s hata verdi: %s", channel.name, type(exc).__name__)
                results.append(False)
        return any(results)
