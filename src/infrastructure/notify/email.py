"""SMTP e-posta kanalı (opsiyonel, Telegram'a ek)."""

from __future__ import annotations

import asyncio
import logging
import smtplib
from email.message import EmailMessage

from src.infrastructure.notify.base import Notifier

logger = logging.getLogger(__name__)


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
            if self._port != 465:
                smtp.ehlo()
                if smtp.has_extn("starttls"):
                    smtp.starttls()
                    smtp.ehlo()
            if self._user:
                smtp.login(self._user, self._password or "")
            smtp.send_message(msg)
