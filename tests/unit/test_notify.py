"""Bildirim katmanı: tekrar bastırma, düzelme, kanallar (ağ/DB yok)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from config.settings import NotifySettings
from src.infrastructure.notify import factory
from src.infrastructure.notify.alerts import STATE_PREFIX, AlertManager
from src.infrastructure.notify.base import (
    CompositeNotifier,
    Level,
    NoopNotifier,
    format_alert,
    format_resolved,
)
from src.infrastructure.notify.email import EmailNotifier
from src.infrastructure.notify.telegram import TelegramNotifier

T0 = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock() -> Clock:
    return Clock(T0)


@pytest.fixture
def alerts(fake_redis, notifier, clock) -> AlertManager:
    return AlertManager(fake_redis, notifier, clock=clock)


# ── AlertManager ──────────────────────────────────────────────────────────────

async def test_first_fire_sends_with_istanbul_first_seen(alerts, notifier, fake_redis):
    assert await alerts.fire("data_stale", Level.CRITICAL, "Canlı veri toplanmıyor", "12 dk")
    assert len(notifier.sent) == 1
    msg = notifier.sent[0]
    assert msg.startswith("🚨 CRITICAL: Canlı veri toplanmıyor")
    assert "İlk görülme: 16.12.2026 12:00" in msg  # UTC+3
    assert fake_redis.ttl[STATE_PREFIX + "data_stale"] > 0


async def test_critical_repeats_at_most_hourly(alerts, notifier, clock):
    await alerts.fire("k", Level.CRITICAL, "t", "d")
    for _ in range(11):  # 5 dk'lık monitor turları, 55 dk
        clock.advance(minutes=5)
        assert not await alerts.fire("k", Level.CRITICAL, "t", "d")
    clock.advance(minutes=5)
    assert await alerts.fire("k", Level.CRITICAL, "t", "d")
    assert len(notifier.sent) == 2


async def test_warning_repeats_at_most_every_six_hours(alerts, notifier, clock):
    await alerts.fire("k", Level.WARNING, "t", "d")
    clock.advance(hours=5, minutes=55)
    assert not await alerts.fire("k", Level.WARNING, "t", "d")
    clock.advance(minutes=5)
    assert await alerts.fire("k", Level.WARNING, "t", "d")
    assert len(notifier.sent) == 2


async def test_escalation_sends_immediately_and_keeps_first_seen(alerts, notifier, clock):
    await alerts.fire("k", Level.WARNING, "t", "d")
    clock.advance(minutes=10)
    assert await alerts.fire("k", Level.CRITICAL, "t", "d")
    assert "İlk görülme: 16.12.2026 12:00" in notifier.sent[1]


async def test_failed_send_is_retried_next_round(fake_redis, clock, notifier_cls):
    flaky = notifier_cls(result=False)
    manager = AlertManager(fake_redis, flaky, clock=clock)
    assert not await manager.fire("k", Level.CRITICAL, "t", "d")
    clock.advance(minutes=5)
    flaky.result = True
    assert await manager.fire("k", Level.CRITICAL, "t", "d")
    assert len(flaky.sent) == 2


async def test_resolve_sends_duration_and_clears_state(alerts, notifier, clock, fake_redis):
    await alerts.fire("data_stale", Level.CRITICAL, "Canlı veri toplanmıyor", "d")
    clock.advance(minutes=42)
    assert await alerts.resolve("data_stale")
    assert notifier.sent[-1] == "✅ Düzeldi: Canlı veri toplanmıyor (süre: 42 dk)"
    assert STATE_PREFIX + "data_stale" not in fake_redis.data
    assert not await alerts.resolve("data_stale")
    assert len(notifier.sent) == 2


async def test_resolve_without_open_alert_is_silent(alerts, notifier):
    assert not await alerts.resolve("never_fired")
    assert notifier.sent == []


async def test_open_alerts_lists_states(alerts):
    await alerts.fire("a", Level.WARNING, "A", "d")
    await alerts.fire("b", Level.CRITICAL, "B", "d")
    open_alerts = await alerts.open_alerts()
    assert set(open_alerts) == {"a", "b"}
    assert open_alerts["b"]["level"] == "critical"


async def test_state_kept_even_without_channel(fake_redis, clock):
    manager = AlertManager(fake_redis, NoopNotifier(), clock=clock)
    await manager.fire("k", Level.WARNING, "t", "d")
    state = json.loads(fake_redis.data[STATE_PREFIX + "k"])
    assert state["level"] == "warning"


async def test_info_level_is_not_an_alert(alerts):
    with pytest.raises(ValueError):
        await alerts.fire("k", Level.INFO, "t", "d")


async def test_notify_event_is_one_shot_without_state(alerts, notifier, fake_redis):
    assert await alerts.notify_event(Level.WARNING, "B2 indirme yolu 24 saat kapatıldı", "2 hata")
    assert notifier.sent[0].startswith("⚠️ WARNING: B2 indirme yolu 24 saat kapatıldı\n2 hata")
    assert not any(key.startswith(STATE_PREFIX) for key in fake_redis.data)
    assert await alerts.open_alerts() == {}

    await alerts.notify_event(Level.INFO, "Arşiv kurtarma — ilk tur (dry-run)", "rapor")
    assert "Arşiv kurtarma — ilk tur (dry-run)" in notifier.sent[1] and "rapor" in notifier.sent[1]
    assert len(notifier.sent) == 2


def test_format_helpers():
    assert format_resolved("X", 0.4) == "✅ Düzeldi: X (süre: 0 dk)"
    text = format_alert(Level.WARNING, "Başlık", "x" * 5000, T0)
    assert text.startswith("⚠️ WARNING: Başlık") and len(text) < 3700


# ── factory ───────────────────────────────────────────────────────────────────

@pytest.fixture
def no_warned():
    factory._warned.clear()
    yield
    factory._warned.clear()


def _settings(**overrides) -> NotifySettings:
    values = dict(
        enabled=True, telegram_bot_token=None, telegram_chat_id=None,
        telegram_api_url="https://api.telegram.org", smtp_host=None, smtp_port=587,
        smtp_user=None, smtp_password=None, smtp_from=None, smtp_to=None,
        warning_repeat_hours=6, critical_repeat_hours=1,
    )
    values.update(overrides)
    return NotifySettings.model_construct(**values)


def test_no_channel_is_noop_and_warns_once(caplog, no_warned):
    caplog.set_level(logging.WARNING, logger=factory.__name__)
    first = factory.build_notifier(_settings())
    second = factory.build_notifier(_settings())
    assert isinstance(first, NoopNotifier) and isinstance(second, NoopNotifier)
    warnings = [r for r in caplog.records if "Bildirim kanalı tanımlı değil" in r.getMessage()]
    assert len(warnings) == 1


def test_disabled_overrides_channels(caplog, no_warned):
    caplog.set_level(logging.WARNING, logger=factory.__name__)
    notifier = factory.build_notifier(
        _settings(enabled=False, telegram_bot_token="tok", telegram_chat_id="1")
    )
    assert isinstance(notifier, NoopNotifier)
    assert "NOTIFY_ENABLED=false" in caplog.text


def test_partial_telegram_config_warns(caplog, no_warned):
    caplog.set_level(logging.WARNING, logger=factory.__name__)
    assert isinstance(factory.build_notifier(_settings(telegram_bot_token="tok")), NoopNotifier)
    assert "birlikte verilmeli" in caplog.text


def test_both_channels_compose(no_warned):
    notifier = factory.build_notifier(_settings(
        telegram_bot_token="tok", telegram_chat_id="1",
        smtp_host="smtp.example.com", smtp_from="a@example.com",
        smtp_to="b@example.com, c@example.com",
    ))
    assert isinstance(notifier, CompositeNotifier)


def test_single_channel_returned_directly(no_warned):
    notifier = factory.build_notifier(_settings(telegram_bot_token="tok", telegram_chat_id="1"))
    assert isinstance(notifier, TelegramNotifier)


async def test_composite_succeeds_if_any_channel_does(notifier_cls):
    class Boom(NoopNotifier):
        async def send(self, text: str) -> bool:
            raise RuntimeError("x")

    ok, bad = notifier_cls(True), notifier_cls(False)
    assert await CompositeNotifier([Boom(), bad, ok]).send("m")
    assert not await CompositeNotifier([Boom(), bad]).send("m")


def test_settings_parse_env(monkeypatch):
    monkeypatch.setenv("NOTIFY_SMTP_TO", "a@example.com, b@example.com,,")
    monkeypatch.setenv("NOTIFY_ENABLED", "false")
    settings = NotifySettings(_env_file=None)
    assert settings.smtp_recipients == ["a@example.com", "b@example.com"]
    assert settings.enabled is False


# ── Telegram ──────────────────────────────────────────────────────────────────

TOKEN = "123456:SECRET-TOKEN-abc"


def _telegram(handler, attempts: int = 3) -> TelegramNotifier:
    return TelegramNotifier(
        TOKEN, "42", api_url="https://tg.test", attempts=attempts, backoff_seconds=0,
        transport=httpx.MockTransport(handler),
    )


async def test_telegram_success_payload():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    assert await _telegram(handler).send("merhaba")
    assert seen[0].url.path == f"/bot{TOKEN}/sendMessage"
    assert json.loads(seen[0].content) == {
        "chat_id": "42", "text": "merhaba", "disable_web_page_preview": True,
    }


async def test_telegram_retries_server_errors_then_succeeds():
    responses = iter([httpx.Response(502), httpx.Response(429), httpx.Response(200)])
    assert await _telegram(lambda request: next(responses)).send("m")


async def test_telegram_gives_up_after_attempts():
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ConnectError("boom", request=request)

    assert not await _telegram(handler).send("m")
    assert len(calls) == 3


async def test_telegram_client_error_is_not_retried():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(400, json={"ok": False, "description": "Bad Request: chat not found"})

    assert not await _telegram(handler).send("m")
    assert len(calls) == 1


async def test_telegram_token_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    state = {"calls": 0}

    def handler(request):
        state["calls"] += 1
        if state["calls"] == 1:
            raise httpx.ConnectError(f"failed {request.url}", request=request)
        return httpx.Response(401, json={"description": "Unauthorized"})

    assert not await _telegram(handler).send("m")
    # httpx kendi INFO logunu tam URL ile yazar; filtre token'ı maskelemeli
    logging.getLogger("httpx").info("HTTP Request: POST https://tg.test/bot%s/sendMessage", TOKEN)
    assert caplog.records
    assert all(TOKEN not in r.getMessage() for r in caplog.records)
    assert "***" in caplog.text


# ── E-posta ───────────────────────────────────────────────────────────────────

class _FakeSMTP:
    instances: list[_FakeSMTP] = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.calls = host, port, []
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ehlo(self):
        self.calls.append("ehlo")

    def has_extn(self, name):
        return True

    def starttls(self):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user))

    def send_message(self, msg):
        self.calls.append(("send", msg["Subject"], msg["To"]))


async def test_email_starttls_login_and_subject(monkeypatch):
    _FakeSMTP.instances.clear()
    monkeypatch.setattr("smtplib.SMTP", _FakeSMTP)
    notifier = EmailNotifier("smtp.test", 587, "a@x.test", ["b@x.test", "c@x.test"], "u", "p")
    assert await notifier.send("🚨 CRITICAL: Başlık\ndetay")
    calls = _FakeSMTP.instances[0].calls
    assert "starttls" in calls and ("login", "u") in calls
    assert ("send", "🚨 CRITICAL: Başlık", "b@x.test, c@x.test") in calls


async def test_email_failure_returns_false_without_secret(monkeypatch, caplog):
    class Failing(_FakeSMTP):
        def login(self, user, password):
            raise OSError(f"auth failed for {password}")

    monkeypatch.setattr("smtplib.SMTP", Failing)
    notifier = EmailNotifier("smtp.test", 587, "a@x.test", ["b@x.test"], "u", "hunter2")
    assert not await notifier.send("m")
    assert "hunter2" not in caplog.text


async def test_email_refuses_login_without_tls(monkeypatch, caplog):
    class Plain(_FakeSMTP):
        def has_extn(self, name):
            return False

    _FakeSMTP.instances.clear()
    monkeypatch.setattr("smtplib.SMTP", Plain)
    notifier = EmailNotifier("smtp.test", 25, "a@x.test", ["b@x.test"], "u", "hunter2")
    assert not await notifier.send("m")
    calls = _FakeSMTP.instances[0].calls
    assert not any(isinstance(c, tuple) and c[0] in ("login", "send") for c in calls)
    assert "STARTTLS sunmuyor" in caplog.text and "hunter2" not in caplog.text


async def test_email_without_credentials_may_send_plain(monkeypatch):
    class Plain(_FakeSMTP):
        def has_extn(self, name):
            return False

    _FakeSMTP.instances.clear()
    monkeypatch.setattr("smtplib.SMTP", Plain)
    assert await EmailNotifier("relay.test", 25, "a@x.test", ["b@x.test"]).send("m")
    assert any(isinstance(c, tuple) and c[0] == "send" for c in _FakeSMTP.instances[0].calls)


async def test_email_ssl_port_logs_in_without_starttls(monkeypatch):
    _FakeSMTP.instances.clear()
    monkeypatch.setattr("smtplib.SMTP_SSL", _FakeSMTP)
    assert await EmailNotifier("smtp.test", 465, "a@x.test", ["b@x.test"], "u", "p").send("m")
    calls = _FakeSMTP.instances[0].calls
    assert ("login", "u") in calls and "starttls" not in calls
