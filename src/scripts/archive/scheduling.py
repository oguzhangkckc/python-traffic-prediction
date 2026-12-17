"""Arşivlenecek saatlerin seçimi (saf fonksiyonlar; DB/ağ yok).

Eskiden her tur en eski arşivlenmemiş saatten başlayıp ardışık max_catchup_hours saat alınıyordu:
o saatler sürekli başarısız olunca yeni saatlere hiç sıra gelmiyordu (2026-08 → 2026-11, her gün
yalnız UTC 11–13 denenip native retention ile kayboldu). Şimdi önce en yeni saat, kalan bütçeyle
en eskiler; başarısız saatler artan beklemeyle tekrar denenir.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from src.scripts.archive.state import FINISHED

BACKOFF_CAP = timedelta(hours=24)


@dataclass(frozen=True)
class HourState:
    hour: datetime
    status: str | None = None
    retry_count: int = 0
    last_attempt_at: datetime | None = None


def retry_delay(retry_count: int) -> timedelta:
    """1, 2, 4, 8, 16, 24, 24 … saat."""
    if retry_count <= 0:
        return timedelta(0)
    return min(timedelta(hours=2 ** min(retry_count - 1, 10)), BACKOFF_CAP)


def next_attempt_at(state: HourState) -> datetime | None:
    if state.status != "failed" or state.last_attempt_at is None:
        return None
    return state.last_attempt_at + retry_delay(state.retry_count)


def is_due(state: HourState, now: datetime) -> bool:
    if state.status in FINISHED:
        return False
    due_at = next_attempt_at(state)
    return due_at is None or now >= due_at


def select_hours(states: Iterable[HourState], now: datetime, limit: int) -> list[datetime]:
    """Bu tur denenecek saatler: önce vadesi gelmiş en yeni saat, sonra en eskiden başlayarak diğerleri."""
    due = sorted(s.hour for s in states if is_due(s, now))
    if not due or limit <= 0:
        return []
    return [due[-1], *due[:-1][: limit - 1]]
