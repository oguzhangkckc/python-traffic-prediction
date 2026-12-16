"""Ayarlardan bildirim kanalı kurar."""

from __future__ import annotations

import logging

from config.settings import NotifySettings
from src.infrastructure.notify.base import CompositeNotifier, NoopNotifier, Notifier
from src.infrastructure.notify.email import EmailNotifier
from src.infrastructure.notify.telegram import TelegramNotifier

logger = logging.getLogger(__name__)

_warned: set[str] = set()


def _warn_once(key: str, message: str) -> None:
    if key not in _warned:
        logger.warning(message)
        _warned.add(key)


def build_notifier(settings: NotifySettings) -> Notifier:
    if not settings.enabled:
        _warn_once("disabled", "NOTIFY_ENABLED=false — alarmlar yalnızca loglanacak")
        return NoopNotifier()

    channels: list[Notifier] = []
    if settings.telegram_bot_token and settings.telegram_chat_id:
        channels.append(
            TelegramNotifier(
                settings.telegram_bot_token,
                settings.telegram_chat_id,
                api_url=settings.telegram_api_url,
            )
        )
    elif settings.telegram_bot_token or settings.telegram_chat_id:
        _warn_once(
            "telegram_partial",
            "NOTIFY_TELEGRAM_BOT_TOKEN ve NOTIFY_TELEGRAM_CHAT_ID birlikte verilmeli — "
            "Telegram kanalı kapalı",
        )

    if settings.smtp_host and settings.smtp_from and settings.smtp_recipients:
        channels.append(
            EmailNotifier(
                settings.smtp_host,
                settings.smtp_port,
                settings.smtp_from,
                settings.smtp_recipients,
                user=settings.smtp_user,
                password=settings.smtp_password,
            )
        )

    if not channels:
        _warn_once(
            "no_channel",
            "Bildirim kanalı tanımlı değil (NOTIFY_TELEGRAM_* / NOTIFY_SMTP_*) — "
            "alarmlar yalnızca loglanacak",
        )
        return NoopNotifier()
    return channels[0] if len(channels) == 1 else CompositeNotifier(channels)
