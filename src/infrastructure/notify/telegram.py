"""Telegram Bot API kanalı (sendMessage)."""

from __future__ import annotations

import asyncio
import logging

import httpx

from src.infrastructure.notify.base import Notifier

logger = logging.getLogger(__name__)

_redacted_secrets: set[str] = set()


class _RedactSecretFilter(logging.Filter):
    """httpx her isteği tam URL'siyle INFO'da loglar; Bot API URL'si token içerir."""

    def __init__(self, secret: str) -> None:
        super().__init__()
        self._secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if self._secret in message:
            record.msg = message.replace(self._secret, "***")
            record.args = ()
        return True


def _install_redaction(secret: str) -> None:
    if secret and secret not in _redacted_secrets:
        logging.getLogger("httpx").addFilter(_RedactSecretFilter(secret))
        _redacted_secrets.add(secret)


class TelegramNotifier(Notifier):
    name = "telegram"

    def __init__(
        self,
        token: str,
        chat_id: str,
        api_url: str = "https://api.telegram.org",
        timeout_seconds: float = 10,
        attempts: int = 3,
        backoff_seconds: float = 2.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._token = token
        self._chat_id = chat_id
        self._url = f"{api_url.rstrip('/')}/bot{token}/sendMessage"
        self._timeout = httpx.Timeout(timeout_seconds)
        self._attempts = attempts
        self._backoff = backoff_seconds
        self._transport = transport
        _install_redaction(token)

    async def send(self, text: str) -> bool:
        payload = {"chat_id": self._chat_id, "text": text, "disable_web_page_preview": True}
        for attempt in range(1, self._attempts + 1):
            try:
                async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as c:
                    resp = await c.post(self._url, json=payload)
                if resp.status_code == 200:
                    return True
                logger.error(
                    "telegram: HTTP %d (%s) — deneme %d/%d",
                    resp.status_code, _description(resp), attempt, self._attempts,
                )
                if 400 <= resp.status_code < 500 and resp.status_code != 429:
                    return False
            except httpx.HTTPError as exc:
                # str(exc) istek URL'sini (token) içerebilir; yalnızca türü loglanır.
                logger.warning(
                    "telegram: %s — deneme %d/%d", type(exc).__name__, attempt, self._attempts
                )
            if attempt < self._attempts:
                await asyncio.sleep(self._backoff * attempt)
        return False


def _description(resp: httpx.Response) -> str:
    try:
        return str(resp.json().get("description", ""))[:200]
    except ValueError:
        return ""
