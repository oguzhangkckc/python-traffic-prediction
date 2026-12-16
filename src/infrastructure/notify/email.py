"""SMTP e-posta kanalı (opsiyonel, Telegram'a ek)."""

from __future__ import annotations

import asyncio
import logging
import smtplib
from email.message import EmailMessage

from src.infrastructure.notify.base import Notifier

logger = logging.getLogger(__name__)


class _InsecureConnectionError(Exception):
    """Kimlik bilgisi var ama bağlantı şifreli değil."""


class EmailNotifier(Notifier):
    name = "email"

    def __init__(
        self,
        host: str,
        port: int,
        sender: str,
        recipients: list[str],
        user: str | None = None,
        password: str | None = None,
        timeout_seconds: float = 10,
    ) -> None:
        self._host = host
        self._port = port
        self._sender = sender
        self._recipients = recipients
        self._user = user
        self._password = password
        self._timeout = timeout_seconds

    async def send(self, text: str) -> bool:
        try:
            await asyncio.to_thread(self._send_sync, text)
            return True
        except _InsecureConnectionError:
            logger.error(
                "e-posta gönderilmedi: %s:%d STARTTLS sunmuyor; kimlik bilgisi şifresiz "
                "bağlantıda gönderilmez (465/SSL ya da STARTTLS destekleyen sunucu kullanın)",
                self._host, self._port,
            )
            return False
        except Exception as exc:
            logger.error("e-posta gönderilemedi: %s", type(exc).__name__)
            return False

    def _send_sync(self, text: str) -> None:
        msg = EmailMessage()
        msg["Subject"] = (text.splitlines()[0] if text else "Trafik sistemi")[:150]
        msg["From"] = self._sender
        msg["To"] = ", ".join(self._recipients)
        msg.set_content(text)

        if self._port == 465:
            smtp: smtplib.SMTP = smtplib.SMTP_SSL(self._host, self._port, timeout=self._timeout)
        else:
            smtp = smtplib.SMTP(self._host, self._port, timeout=self._timeout)
        with smtp:
            encrypted = self._port == 465
            if not encrypted:
                smtp.ehlo()
                if smtp.has_extn("starttls"):
                    smtp.starttls()
                    smtp.ehlo()
                    encrypted = True
            if self._user:
                if not encrypted:
                    raise _InsecureConnectionError
                smtp.login(self._user, self._password or "")
            smtp.send_message(msg)
