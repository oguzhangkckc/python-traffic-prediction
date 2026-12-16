"""Takvim istisnaları cache'ini worker process'inde güncel tutan ARQ job'ı."""

from __future__ import annotations

import logging

from src.data.preprocessors import holiday_calendar

logger = logging.getLogger(__name__)


async def refresh_calendar_overrides(ctx: dict) -> int:
    """calendar_overrides → process içi takvim cache'i (tahmin job'ları aynı process'te okur)."""
    return await holiday_calendar.refresh_calendar_overrides()


async def calendar_startup() -> None:
    try:
        await holiday_calendar.refresh_calendar_overrides()
    except Exception as exc:
        logger.warning("Takvim istisnaları açılışta yüklenemedi, istisnasız devam: %s", type(exc).__name__)
