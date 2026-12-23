"""monitor_system orkestrasyonu: kontrol izolasyonu, alarm akışı, health durumu (DB/ağ yok)."""

from __future__ import annotations

from contextlib import asynccontextmanager

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from config.settings import NotifySettings
from src.infrastructure.notify.alerts import AlertManager
from src.infrastructure.notify.base import NoopNotifier
from src.services import monitor_worker
from src.services.job_heartbeat import mark_worker_started, record_job_result
from src.services.monitor_checks import ArchiveStats
from src.services.tkm_metrics import record_collection

NOW = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)
SILENCES = {"collect_segment_traffic": timedelta(minutes=10)}


class World:
    """monitor_worker'ın DB/disk/env okumalarının sahte karşılıkları."""

    def __init__(self) -> None:
        self.latest: datetime | None | Exception = NOW - timedelta(minutes=2)
        self.prediction: datetime | None = NOW - timedelta(minutes=30)
        self.db_size: int | Exception = 2 * 1024**3
        self.archive: ArchiveStats | Exception = ArchiveStats(0, 0, NOW - timedelta(hours=1))
        self.chunks: tuple[int, datetime | None] = (26, NOW - timedelta(hours=26))
        self.probe_error: dict[str, str | None] = {"upload_error": None, "download_error": None}
        self.probes: list[datetime] = []
        self.previous: list[dict | None] = []
        self.disk: float | None = 40.0
        self.download_type: str | None = "s3"
        self.cgroup: tuple[int | None, int | None] = (None, None)
        self.secrets: dict[str, str] = {}
        self.pings: list[tuple[str, str | None]] = []
        self.locations: list[tuple[str, bool, datetime | None]] = [
            ("FSM_AVRUPA", True, NOW - timedelta(hours=1)),
            ("KUMKAPI", False, None),
        ]

    @staticmethod
    def _value(value):
        if isinstance(value, Exception):
            raise value
        return value


@pytest.fixture
def world(monkeypatch) -> World:
    w = World()

    async def latest():
        return w._value(w.latest)

    async def prediction():
        return w.prediction

    async def db_size():
        return w._value(w.db_size)

    async def archive(now):
        return w._value(w.archive)

    async def latest_archived():
        return NOW - timedelta(hours=2)

    async def chunks():
        return w.chunks

    async def probe(archive_settings, latest_hour, now, previous=None):
        w.probes.append(now)
        w.previous.append(previous)
        return {
            "checked_at": now.isoformat(), "upload_remote": "b2:traffic-archive",
            "download_remote": "b2s3:traffic-archive", "download_remote_type": w.download_type, **w.probe_error,
        }

    async def ping(url, failure_reason):
        w.pings.append((url, failure_reason))

    async def locations(now):
        return w.locations

    monkeypatch.setattr(monitor_worker, "latest_collected_at", latest)
    monkeypatch.setattr(monitor_worker, "latest_prediction_at", prediction)
    monkeypatch.setattr(monitor_worker, "database_size_bytes", db_size)
    monkeypatch.setattr(monitor_worker, "archive_stats", archive)
    monkeypatch.setattr(monitor_worker, "latest_archived_hour", latest_archived)
    monkeypatch.setattr(monitor_worker, "chunk_stats", chunks)
    monkeypatch.setattr(monitor_worker, "probe_b2_access", probe)
    monkeypatch.setattr(monitor_worker, "disk_used_pct", lambda path: w.disk)
    monkeypatch.setattr(monitor_worker, "secret_env", lambda: w.secrets)
    monkeypatch.setattr(monitor_worker, "_ping_healthcheck", ping)
    monkeypatch.setattr(monitor_worker, "location_data_latest", locations)
    monkeypatch.setattr(monitor_worker, "cgroup_memory", lambda: w.cgroup)

    @asynccontextmanager
    async def no_db():
        raise ConnectionError("birim testinde DB yok")
        yield

    monkeypatch.setattr("src.infrastructure.database.connection.AsyncSessionLocal", no_db)
    return w


def _settings(ping_url: str | None = None, archive_enabled: bool = True):
    return SimpleNamespace(
        archive=SimpleNamespace(enabled=archive_enabled, retention_hours=24, download_remote="b2s3:traffic-archive"),
        monitor=SimpleNamespace(enabled=True, disk_path="/var/lib/traffic-archive", healthcheck_ping_url=ping_url),
        notify=NotifySettings.model_construct(warning_repeat_hours=6, critical_repeat_hours=1),
        tkm=SimpleNamespace(segment_collect_interval_minutes=5),
        prediction=SimpleNamespace(max_data_age_hours=3),
        segment_forecast=SimpleNamespace(enabled=False, artifacts_dir="/yok"),
        admin=SimpleNamespace(password="admin123", jwt_secret="change-me-in-production-32bytes!!",
                              credentials_enforce=False),
        app=SimpleNamespace(app_env="development"),
    )


async def _healthy_redis(redis) -> None:
    await mark_worker_started(redis, NOW - timedelta(hours=1))
    await record_job_result(redis, "collect_segment_traffic", True, 3.0, now=NOW - timedelta(minutes=1))
    await record_collection(redis, 12000, 0, NOW, now=NOW - timedelta(minutes=1))


async def _run(redis, notifier, settings=None, now=NOW) -> bool:
    alerts = AlertManager(redis, notifier, clock=lambda: now)
    return await monitor_worker.run_monitor(redis, settings or _settings(), alerts, now, SILENCES)


async def test_all_healthy_sends_nothing_and_writes_status(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    assert await _run(fake_redis, notifier) is True
    assert notifier.sent == []
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert status["open_alerts"] == 0
    assert status["data_latest_at"] == world.latest.isoformat()
    assert status["archive_backlog_hours"] == 1.0
    assert status["archive_recovery_pending"] == 0 and status["archive_lost_hours"] == 0
    assert status["segment_traffic_chunks"] == 26
    assert status["segment_traffic_oldest_chunk"] == (NOW - timedelta(hours=26)).isoformat()
    assert status["b2_access"] == {
        "checked_at": NOW.isoformat(), "upload_ok": True, "download_ok": True, "upload_kind": None,
        "download_kind": None, "download_remote_type": "s3", "download_closed_until": None,
        "download_closed_reason": None,
    }
    assert status["restore_drill_last_ok"] is None
    assert status["jobs"]["collect_segment_traffic"] == (NOW - timedelta(minutes=1)).isoformat()
    assert status["disk_used_pct"] == 40.0
    assert fake_redis.ttl[monitor_worker.STATUS_KEY] == monitor_worker.STATUS_TTL_SECONDS


async def test_redis_eviction_increase_is_critical_then_resolves(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    fake_redis.data["__info__"] = {"used_memory": 40 * 2**20, "maxmemory": 512 * 2**20, "evicted_keys": 0}
    await _run(fake_redis, notifier)
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert status["redis_evicted_keys"] == 0 and "redis_eviction" not in status["open_alert_keys"]
    assert fake_redis.data[monitor_worker.EVICTED_KEY] == "0"
    assert monitor_worker.EVICTED_KEY not in fake_redis.ttl

    fake_redis.data["__info__"]["evicted_keys"] = 4
    await _run(fake_redis, notifier, now=NOW + timedelta(minutes=5))
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert "redis_eviction" in status["open_alert_keys"] and status["redis_evicted_keys"] == 4
    assert any("Redis anahtar sildi (eviction)" in m and "4 anahtar atıldı" in m for m in notifier.sent)

    await _run(fake_redis, notifier, now=NOW + timedelta(minutes=10))
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert "redis_eviction" not in status["open_alert_keys"]


async def test_segment_model_missing_and_redis_memory_high_warn(world, fake_redis, notifier, tmp_path):
    await _healthy_redis(fake_redis)
    settings = _settings()
    settings.segment_forecast = SimpleNamespace(enabled=True, artifacts_dir=str(tmp_path))
    fake_redis.data["__info__"] = {"used_memory": 400 * 2**20, "maxmemory": 512 * 2**20,
                                   "maxmemory_policy": "volatile-lru"}
    await _run(fake_redis, notifier, settings)
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert {"segfc_model", "redis_memory"} <= set(status["open_alert_keys"])
    assert status["segfc_version"] is None and status["redis_used_pct"] == 78.1
    assert any("Segment tahmin modeli yok" in m for m in notifier.sent)
    assert any("Redis belleği dolmak üzere" in m for m in notifier.sent)

    (tmp_path / "v1").mkdir()
    (tmp_path / "v1" / "meta.json").write_text("{}")
    (tmp_path / "LATEST").write_text("v1")
    fake_redis.data["__info__"] = {"used_memory": 40 * 2**20, "maxmemory": 512 * 2**20}
    await _run(fake_redis, notifier, settings, now=NOW + timedelta(minutes=5))
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert status["segfc_version"] == "v1"
    assert not {"segfc_model", "redis_memory"} & set(status["open_alert_keys"])


async def test_chunk_backlog_warns_and_reports_oldest_chunk(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    world.chunks = (332, NOW - timedelta(days=9))
    await _run(fake_redis, notifier)
    assert len(notifier.sent) == 1 and "segment_traffic'te eski chunk birikiyor" in notifier.sent[0]
    assert "332 chunk" in notifier.sent[0]
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert status["segment_traffic_chunks"] == 332


async def test_unmapped_location_is_listed_but_does_not_alarm(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    await _run(fake_redis, notifier)
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert status["unmapped_locations"] == ["KUMKAPI"]
    assert status["location_data_age_hours"] == {"FSM_AVRUPA": 1.0}
    assert "predictions_degraded" not in status["open_alert_keys"]


async def test_stale_locations_raise_one_degraded_warning(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    world.locations = [
        ("FSM_AVRUPA", True, NOW - timedelta(hours=5)),
        ("FSM_AVRUPA_DONUS", True, None),
        ("D100_15TEMMUZ_AVRUPA", True, NOW - timedelta(hours=1)),
        ("KUMKAPI", False, None),
    ]
    await _run(fake_redis, notifier)
    degraded = [m for m in notifier.sent if "Tahminler gerçek ölçüm olmadan üretiliyor" in m]
    assert len(degraded) == 1
    assert "FSM_AVRUPA (5.0 sa)" in degraded[0] and "FSM_AVRUPA_DONUS (hiç ölçüm yok)" in degraded[0]
    assert "D100_15TEMMUZ_AVRUPA" not in degraded[0] and "KUMKAPI" not in degraded[0]

    world.locations = [(code, mapped, NOW) for code, mapped, _ in world.locations]
    await _run(fake_redis, notifier, now=NOW + timedelta(minutes=5))
    assert any(m.startswith("✅ Düzeldi: Tahminler gerçek ölçüm olmadan üretiliyor") for m in notifier.sent)


async def test_stale_data_alerts_then_recovers(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    world.latest = NOW - timedelta(minutes=12)
    await _run(fake_redis, notifier)
    assert any(m.startswith("🚨 CRITICAL: Canlı veri toplanmıyor") for m in notifier.sent)

    sent_before = len(notifier.sent)
    await _run(fake_redis, notifier, now=NOW + timedelta(minutes=5))
    assert len(notifier.sent) == sent_before  # 1 saat dolmadan tekrar yok

    world.latest = NOW + timedelta(minutes=29)
    await _run(fake_redis, notifier, now=NOW + timedelta(minutes=30))
    assert "✅ Düzeldi: Canlı veri toplanmıyor (süre: 30 dk)" in notifier.sent


async def test_one_failing_check_does_not_stop_others(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    world.archive = RuntimeError("archive_state yok")
    world.latest = NOW - timedelta(minutes=20)
    assert await _run(fake_redis, notifier) is False
    titles = "\n".join(notifier.sent)
    assert "İzleme kontrolü çalışmadı: archive" in titles
    assert "Canlı veri toplanmıyor" in titles
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert "disk_used_pct" in status and "jobs" in status


async def test_check_error_resolves_when_check_works_again(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    world.archive = RuntimeError("x")
    await _run(fake_redis, notifier)
    world.archive = ArchiveStats(0, 0, NOW - timedelta(hours=1))
    assert await _run(fake_redis, notifier, now=NOW + timedelta(minutes=5)) is True
    assert notifier.sent[-1].startswith("✅ Düzeldi: İzleme kontrolü çalışmadı: archive")


async def test_recovery_pending_warns_separately_and_lost_stays_silent(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    world.archive = ArchiveStats(0, 0, NOW - timedelta(hours=1), recovery_pending=285, lost_count=40)
    assert await _run(fake_redis, notifier) is True
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert status["open_alert_keys"] == ["archive_recovery_pending"]
    assert status["archive_backlog_hours"] == 1.0
    assert status["archive_lost_hours"] == 40
    assert len(notifier.sent) == 1 and "Arşiv kurtarma bekliyor" in notifier.sent[0]

    world.archive = ArchiveStats(0, 0, None, recovery_pending=0, lost_count=325)
    await _run(fake_redis, notifier, now=NOW + timedelta(minutes=5))
    assert notifier.sent[-1].startswith("✅ Düzeldi: Arşiv kurtarma bekliyor")
    assert json.loads(fake_redis.data[monitor_worker.STATUS_KEY])["open_alert_keys"] == []


async def test_b2_access_probe_runs_every_6_hours_and_warns(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    await _run(fake_redis, notifier)
    await _run(fake_redis, notifier, now=NOW + timedelta(hours=5, minutes=55))
    assert world.probes == [NOW]

    world.probe_error = {"upload_error": None, "download_error": "Couldn't connect: f003 (30 sn)"}
    later = NOW + timedelta(hours=6)
    await _keep_fresh(fake_redis, world, later)
    await _run(fake_redis, notifier, now=later)
    assert world.probes == [NOW, later]
    warning = [m for m in notifier.sent if "B2 erişim sorunu" in m]
    assert len(warning) == 1
    assert "B2'de yeni bir alan adı engellenmiş olabilir: indirme (b2s3:traffic-archive)" in warning[0]
    b2 = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])["b2_access"]
    assert b2["upload_ok"] is True and b2["download_ok"] is False


async def test_b2_access_quota_warns_with_quota_message_then_escalates(world, fake_redis, notifier):
    """Kabul kriteri: kotadan gelen 403 "B2 günlük kotası doldu" mesajı üretir."""
    await _healthy_redis(fake_redis)
    world.probe_error = {
        "upload_error": None, "download_error": "rclone cat başarısız (exit 1): api error Forbidden: Forbidden",
        "download_kind": "quota", "quota_since": NOW.isoformat(),
    }
    await _run(fake_redis, notifier)
    [warning] = [m for m in notifier.sent if "B2 erişim sorunu" in m]
    assert "B2 günlük kotası doldu (00:00 UTC'de sıfırlanır; Caps & Alerts)" in warning
    assert world.previous == [None]

    later = NOW + timedelta(hours=6)
    await _keep_fresh(fake_redis, world, later)
    await _run(fake_redis, notifier, now=later)
    assert world.previous[-1]["quota_since"] == NOW.isoformat()
    b2 = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])["b2_access"]
    assert b2["download_kind"] == "quota" and b2["download_ok"] is False

    two_days = NOW + timedelta(days=2)
    await _keep_fresh(fake_redis, world, two_days)
    await _run(fake_redis, notifier, now=two_days)
    escalated = [m for m in notifier.sent if "B2 erişim sorunu" in m]
    assert "CRITICAL" in escalated[-1] and "iki sıfırlamadan sonra da dolu" in escalated[-1]
    assert all("iki sıfırlamadan" not in m for m in escalated[:-1])


async def test_restore_drill_staleness_is_watched_from_first_run(world, fake_redis, notifier):
    from src.scripts.archive.restore_drill import LAST_OK_KEY, WATCH_SINCE_KEY

    await _healthy_redis(fake_redis)
    await _run(fake_redis, notifier)
    assert fake_redis.data[WATCH_SINCE_KEY] == NOW.isoformat()

    later = NOW + timedelta(days=8, hours=1)
    await _keep_fresh(fake_redis, world, later)
    await _run(fake_redis, notifier, now=later)
    assert any("Geri yükleme tatbikatı yapılmıyor" in m for m in notifier.sent)

    await fake_redis.set(LAST_OK_KEY, (later - timedelta(hours=1)).isoformat())
    after = later + timedelta(minutes=5)
    await _keep_fresh(fake_redis, world, after)
    await _run(fake_redis, notifier, now=after)
    assert notifier.sent[-1].startswith("✅ Düzeldi: Geri yükleme tatbikatı yapılmıyor")
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert status["restore_drill_last_ok"] == (later - timedelta(hours=1)).isoformat()


async def test_b2_access_status_shows_open_download_breaker(world, fake_redis, notifier):
    from src.services.b2_download_breaker import DownloadBreaker

    await _healthy_redis(fake_redis)
    breaker = DownloadBreaker(fake_redis, NOW - timedelta(hours=1))
    await breaker.record_failure("e1")
    await breaker.record_failure("e2")
    await _run(fake_redis, notifier)
    b2 = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])["b2_access"]
    assert b2["download_closed_until"] == (NOW + timedelta(hours=23)).isoformat()
    assert b2["download_closed_reason"] == "other"


async def test_b2_access_skipped_when_archive_disabled(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    await _run(fake_redis, notifier, settings=_settings(archive_enabled=False))
    assert world.probes == []
    assert "b2_access" not in json.loads(fake_redis.data[monitor_worker.STATUS_KEY])


async def test_db_down_reports_data_stale_once(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    world.latest = ConnectionRefusedError("db")
    world.db_size = ConnectionRefusedError("db")
    await _run(fake_redis, notifier)
    open_keys = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])["open_alert_keys"]
    assert "data_stale" in open_keys
    assert "check_error:data" not in open_keys and "check_error:disk" not in open_keys
    assert any("Veritabanı sorgusu başarısız" in m for m in notifier.sent)


async def test_archive_skipped_when_disabled(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    world.archive = RuntimeError("çağrılmamalı")
    assert await _run(fake_redis, notifier, settings=_settings(archive_enabled=False)) is True
    assert notifier.sent == []


async def test_job_heartbeat_alert(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    await record_job_result(fake_redis, "collect_segment_traffic", True, 3.0, now=NOW - timedelta(minutes=25))
    await _run(fake_redis, notifier)
    assert any("Job sessiz: collect_segment_traffic" in m and "CRITICAL" in m for m in notifier.sent)


async def test_secret_expiry_alert(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    world.secrets = {"SECRET_EXPIRY_GHCR_PAT": "2026-12-20"}
    await _run(fake_redis, notifier)
    assert any("Sır süresi doluyor: GHCR_PAT" in m for m in notifier.sent)


async def test_healthcheck_ping_ok_and_fail(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    settings = _settings(ping_url="https://hc.test/abc")
    await _run(fake_redis, notifier, settings=settings)
    world.latest = NOW - timedelta(minutes=30)
    await _run(fake_redis, notifier, settings=settings)
    assert world.pings[0] == ("https://hc.test/abc", None)
    url, reason = world.pings[1]
    assert url == "https://hc.test/abc"
    assert reason.startswith("Açık critical alarm: ") and "Canlı veri toplanmıyor" in reason


async def _keep_fresh(redis, world, t: datetime) -> None:
    """t anında toplama sağlıklı: veri, heartbeat ve TKM Date taze."""
    world.latest = t - timedelta(minutes=1)
    await record_job_result(redis, "collect_segment_traffic", True, 3.0, now=t - timedelta(minutes=1))
    await record_collection(redis, 12000, 0, t, now=t - timedelta(minutes=1))


async def test_undelivered_alert_fails_ping_after_30_min_then_recovers(world, fake_redis, notifier_cls):
    await _healthy_redis(fake_redis)
    world.prediction = NOW - timedelta(hours=3)  # yalnız predictions_stale (warning)
    broken = notifier_cls(result=False)
    settings = _settings(ping_url="https://hc.test/abc")

    await _run(fake_redis, broken, settings=settings)
    assert world.pings[-1] == ("https://hc.test/abc", None)  # henüz 30 dk olmadı

    later = NOW + timedelta(minutes=35)
    await _keep_fresh(fake_redis, world, later)
    await _run(fake_redis, broken, settings=settings, now=later)
    url, reason = world.pings[-1]
    assert reason == "1 alarm iletilemedi: predictions_stale"
    assert len(broken.sent) == 2  # her turda yeniden denendi

    broken.result = True  # kanal düzeldi
    recovered = NOW + timedelta(minutes=40)
    await _keep_fresh(fake_redis, world, recovered)
    await _run(fake_redis, broken, settings=settings, now=recovered)
    assert broken.sent[-1].startswith("⚠️ WARNING: Lokasyon tahminleri üretilmiyor")
    assert world.pings[-1] == ("https://hc.test/abc", None)


async def test_noop_channel_is_not_undelivered(world, fake_redis):
    await _healthy_redis(fake_redis)
    world.prediction = NOW - timedelta(hours=3)
    settings = _settings(ping_url="https://hc.test/abc")
    for minutes in (0, 35):
        t = NOW + timedelta(minutes=minutes)
        await _keep_fresh(fake_redis, world, t)
        alerts = AlertManager(fake_redis, NoopNotifier(), clock=lambda t=t: t)
        await monitor_worker.run_monitor(fake_redis, settings, alerts, t, SILENCES)
    assert world.pings == [("https://hc.test/abc", None), ("https://hc.test/abc", None)]


def test_failure_reason_is_clipped_to_1kb():
    open_alerts = {
        f"k{i}": {"level": "critical", "title": "Çok uzun başlık " * 10, "last_sent": "x"}
        for i in range(20)
    }
    reason = monitor_worker.healthcheck_failure_reason(open_alerts, [f"k{i}" for i in range(20)])
    assert len(reason.encode("utf-8")) <= monitor_worker.PING_BODY_MAX_BYTES
    assert reason.endswith("…")
    assert monitor_worker.healthcheck_failure_reason({"w": {"level": "warning", "title": "t"}}, []) is None


async def test_failing_weekly_job_alerts_across_worker_restarts(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    weekly = {"sync_segment_geometry": timedelta(days=8)}
    await record_job_result(fake_redis, "sync_segment_geometry", True, 9.0, now=NOW - timedelta(days=9))
    await record_job_result(fake_redis, "sync_segment_geometry", False, 9.0, "x", now=NOW - timedelta(days=2))
    await mark_worker_started(fake_redis, NOW - timedelta(hours=1))  # yakın zamanda deploy
    alerts = AlertManager(fake_redis, notifier, clock=lambda: NOW)
    await monitor_worker.run_monitor(fake_redis, _settings(), alerts, NOW, weekly)
    assert any(m.startswith("⚠️ WARNING: Job sessiz: sync_segment_geometry") for m in notifier.sent)


async def test_no_ping_without_url(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    await _run(fake_redis, notifier)
    assert world.pings == []


async def test_ping_healthcheck_url_and_errors(monkeypatch, caplog):
    seen = []

    def handler(request):
        seen.append((request.method, str(request.url), request.content))
        if request.url.path.endswith("/fail"):
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(200)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        monitor_worker.httpx, "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    await monitor_worker._ping_healthcheck("https://hc.test/abc/", None)
    await monitor_worker._ping_healthcheck("https://hc.test/abc", "1 alarm iletilemedi: disk")
    assert seen == [
        ("GET", "https://hc.test/abc", b""),
        ("POST", "https://hc.test/abc/fail", "1 alarm iletilemedi: disk".encode()),
    ]
    assert "ConnectError" in caplog.text


async def test_runs_without_any_notify_env(world, fake_redis, monkeypatch):
    for var in ("NOTIFY_TELEGRAM_BOT_TOKEN", "NOTIFY_TELEGRAM_CHAT_ID", "NOTIFY_SMTP_HOST"):
        monkeypatch.delenv(var, raising=False)
    settings = _settings()
    settings.notify = NotifySettings(_env_file=None)
    world.latest = None
    alerts = monitor_worker._alert_manager(fake_redis, settings)
    assert await monitor_worker.run_monitor(fake_redis, settings, alerts, NOW, SILENCES) is True
    assert "data_stale" in json.loads(fake_redis.data[monitor_worker.STATUS_KEY])["open_alert_keys"]


async def test_read_health_status(fake_redis):
    assert await monitor_worker.read_health_status(fake_redis, NOW) == {
        "monitor_checked_at": None, "data_age_seconds": None, "archive_backlog_hours": None,
        "open_alerts": None, "jobs": {},
    }
    await fake_redis.set(monitor_worker.STATUS_KEY, json.dumps({
        "checked_at": NOW.isoformat(), "data_latest_at": (NOW - timedelta(minutes=4)).isoformat(),
        "archive_backlog_hours": 1.5, "open_alerts": 2, "jobs": {"a": None},
    }))
    await record_collection(fake_redis, 1, 0, None, now=NOW - timedelta(seconds=30))
    health = await monitor_worker.read_health_status(fake_redis, NOW)
    assert health["data_age_seconds"] == 30.0  # Redis'teki son toplama daha taze
    assert health["open_alerts"] == 2 and health["archive_backlog_hours"] == 1.5


async def test_daily_summary_body(world, fake_redis):
    for i in range(144):
        await record_collection(fake_redis, 12000, 0, None, now=NOW - timedelta(minutes=5 * i))
    open_alerts = {"disk": {"level": "warning", "title": "Disk doluyor"}}
    world.disk = 81.5
    body = await monitor_worker.build_daily_summary(
        fake_redis, _settings(archive_enabled=False), NOW, open_alerts
    )
    assert "Toplanan snapshot (24 sa): 144/288 (kapsama %50.0)" in body
    assert "Arşiv: kapalı" in body
    assert "Disk: %81.5 · veritabanı 2.00 GB" in body
    assert "Açık alarm: 1" in body and "[warning] Disk doluyor" in body
    assert "Tahmin hatası: okunamadı (ConnectionError)" in body


async def test_daily_summary_forecast_and_swap_lines(world, fake_redis, monkeypatch):
    from src.services import forecast_metrics
    from src.services.location_worker import SWAP_LAST_KEY

    @asynccontextmanager
    async def session():
        yield object()

    async def lines(sess, day):
        return [f"Tahmin hatası ({day}, MAE km/s, 1/6/24 sa):", "  • KUMKAPI 4.0/6.5/8.1 (n 23)"]

    monkeypatch.setattr("src.infrastructure.database.connection.AsyncSessionLocal", session)
    monkeypatch.setattr(forecast_metrics, "summary_lines", lines)
    await fake_redis.set(SWAP_LAST_KEY, json.dumps({"checked_at": NOW.isoformat(), "pairs": [
        {"pair": ["KUMKAPI", "KUMKAPI_DONUS"], "n": 160, "mae_direct": [5.0, 6.0], "mae_swapped": [9.5, 9.0],
         "suspect": False, "basis": "dedektör profili",
         "profile": {"dr": 0.41, "dmae": 3.2, "decision": "uyumlu", "pair": ["KUMKAPI", "KUMKAPI_DONUS"]}},
        {"pair": ["D100_KARTAL", "D100_KARTAL_DONUS"], "n": 0, "mae_direct": None, "mae_swapped": None,
         "suspect": False, "profile": None, "basis": "tahmin"},
    ]}))
    body = await monitor_worker.build_daily_summary(fake_redis, _settings(archive_enabled=False), NOW, {})
    assert "KUMKAPI 4.0/6.5/8.1 (n 23)" in body
    assert ("KUMKAPI/KUMKAPI_DONUS: canlı 24 sa MAE g/d 5.0/6.0, takaslı 9.5/9.0 (n 160) · dedektör profili "
            "Δr +0.41 → uyumlu [karar: dedektör profili]") in body
    assert "D100_KARTAL/D100_KARTAL_DONUS: veri yok [karar: tahmin]" in body


async def test_calendar_check_warns_when_next_year_bayrams_missing(world, fake_redis, notifier, monkeypatch):
    from src.data.preprocessors import holiday_calendar

    await _healthy_redis(fake_redis)
    assert await _run(fake_redis, notifier) is True  # gerçek paket 2027 bayramlarını döndürür

    asked = []

    def no_bayrams(year):
        asked.append(year)
        return {"Ramazan Bayramı": (), "Kurban Bayramı": ()}

    monkeypatch.setattr(holiday_calendar, "religious_holidays", no_bayrams)
    await _run(fake_redis, notifier, now=NOW + timedelta(minutes=5))
    assert asked == [2027]
    assert any("holidays paketi güncellenmeli" in m and "2027" in m for m in notifier.sent)


async def test_calendar_check_crash_is_guarded(world, fake_redis, notifier, monkeypatch):
    from src.data.preprocessors import holiday_calendar

    def boom(year):
        raise RuntimeError("paket bozuk")

    await _healthy_redis(fake_redis)
    monkeypatch.setattr(holiday_calendar, "religious_holidays", boom)
    await _run(fake_redis, notifier)
    titles = "\n".join(notifier.sent)
    assert "İzleme kontrolü çalışmadı: calendar" in titles
    assert "disk_used_pct" in json.loads(fake_redis.data[monitor_worker.STATUS_KEY])



# ── Faz 7a: admin kimlik bilgisi, indirme remote'u, worker belleği, disk dolma tahmini ──────────

async def test_admin_credentials_follow_api_report_over_worker_env(world, fake_redis, notifier):
    from src.services import admin_credentials

    await _healthy_redis(fake_redis)
    settings = _settings()
    settings.admin.credentials_enforce = True  # APP_ENV development kalır: kontrol ona bakmaz
    # api raporu yok: worker kendi ortamını değerlendirir (varsayılan parola + secret)
    await _run(fake_redis, notifier, settings)
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert status["admin_credentials"]["source"] == "worker"
    assert "admin_credentials" in status["open_alert_keys"]
    assert any("Admin kimlik bilgileri güvensiz" in m and "worker ortamı" in m for m in notifier.sent)
    assert not any("admin123" in m for m in notifier.sent)

    # .env düzeltilip yalnız api yeniden oluşturuldu: api'nin raporu worker'ın eski ortamından önce gelir
    await admin_credentials.write_report(fake_redis, [], True, NOW)
    await _run(fake_redis, notifier, settings, now=NOW + timedelta(minutes=5))
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert status["admin_credentials"] == {"ok": True, "source": "api", "problems": []}
    assert "admin_credentials" not in status["open_alert_keys"]


async def test_native_b2_download_remote_warns(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    world.download_type = "b2"
    await _run(fake_redis, notifier)
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert "archive_download_remote" in status["open_alert_keys"]
    assert status["b2_access"]["download_remote_type"] == "b2"
    assert any("B2 indirme remote'u engelli yola işaret ediyor" in m and "rclone tipi: b2" in m
               for m in notifier.sent)


async def test_worker_memory_warns_and_keeps_daily_peaks_with_ttl(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    limit = 2560 * 2**20
    world.cgroup = (int(0.75 * limit), limit)
    await _run(fake_redis, notifier)
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert "worker_memory" in status["open_alert_keys"]
    assert status["worker_memory"]["pct"] == 75.0
    today = NOW.astimezone(monitor_worker.ISTANBUL).date().isoformat()
    key = monitor_worker.WORKER_MEM_PEAK_KEY.format(day=today)
    assert fake_redis.ttl[key] == 8 * 86400
    assert status["worker_memory"]["peaks_mb"] == {today: 1920}

    # Daha düşük ölçüm tepeyi düşürmez; alarm düzelir
    world.cgroup = (int(0.40 * limit), limit)
    await _run(fake_redis, notifier, now=NOW + timedelta(minutes=5))
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert status["worker_memory"]["peaks_mb"] == {today: 1920}
    assert "worker_memory" not in status["open_alert_keys"]

    # cgroup okunamıyorsa (dev makinesi) kontrol yok, alarm yok
    world.cgroup = (None, None)
    await _run(fake_redis, notifier, now=NOW + timedelta(minutes=10))
    assert json.loads(fake_redis.data[monitor_worker.STATUS_KEY])["worker_memory"] is None


async def test_disk_forecast_from_daily_samples(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    # Günde %3 artış, son gün %60 → ~10 günde %90
    for i, pct in enumerate([45.0, 48.0, 51.0, 54.0, 57.0]):
        day = (NOW - timedelta(days=5 - i)).astimezone(monitor_worker.ISTANBUL).date().isoformat()
        fake_redis.data[monitor_worker.DISK_DAILY_KEY.format(day=day)] = json.dumps(
            {"disk_used_pct": pct, "db_size_bytes": (10 + i) * 1024**3})
    world.disk = 60.0
    await _run(fake_redis, notifier)
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert len(status["disk_daily"]) == 6 and status["disk_daily"][-1]["disk_used_pct"] == 60.0
    today = NOW.astimezone(monitor_worker.ISTANBUL).date().isoformat()
    assert fake_redis.ttl[monitor_worker.DISK_DAILY_KEY.format(day=today)] == 15 * 86400
    assert "disk_forecast" in status["open_alert_keys"]
    assert any("Disk dolma tahmini" in m and "günde %+3.00" in m for m in notifier.sent)


def test_cgroup_memory_reads_v2_and_v1(tmp_path):
    v2 = tmp_path / "v2"
    v2.mkdir()
    (v2 / "memory.current").write_text("900\n")
    (v2 / "memory.max").write_text("2000\n")
    (v2 / "memory.stat").write_text("anon 500\nfile 400\ninactive_file 300\nactive_file 100\n")
    assert monitor_worker.cgroup_memory(v2) == (600, 2000)
    (v2 / "memory.max").write_text("max\n")
    assert monitor_worker.cgroup_memory(v2) == (600, None)

    v1 = tmp_path / "v1"
    (v1 / "memory").mkdir(parents=True)
    (v1 / "memory" / "memory.usage_in_bytes").write_text("1000")
    (v1 / "memory" / "memory.limit_in_bytes").write_text(str(2**63 - 4096))
    (v1 / "memory" / "memory.stat").write_text("total_inactive_file 250\n")
    assert monitor_worker.cgroup_memory(v1) == (750, None)
    assert monitor_worker.cgroup_memory(tmp_path / "yok") == (None, None)


async def test_rolled_back_deploy_warns_until_next_successful_deploy(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    record = {"tag": "sha-2222222", "sha": "2222222", "status": "rolled_back", "rollback": "sha-1111111",
              "reason": "smoke", "at": "2026-12-22T09:00:00Z", "trigger": "push"}
    fake_redis.data[monitor_worker.DEPLOY_LAST_KEY] = json.dumps(record)
    await _run(fake_redis, notifier)
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert status["deploy"] == record
    assert "deploy_rollback" in status["open_alert_keys"]
    assert any("Son deploy geri döndürüldü" in m and "sha-1111111" in m for m in notifier.sent)

    record.update(status="ok", rollback=None, reason=None, tag="sha-3333333")
    fake_redis.data[monitor_worker.DEPLOY_LAST_KEY] = json.dumps(record)
    await _run(fake_redis, notifier, now=NOW + timedelta(minutes=5))
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert "deploy_rollback" not in status["open_alert_keys"]


async def test_no_deploy_record_is_quiet(world, fake_redis, notifier):
    await _healthy_redis(fake_redis)
    await _run(fake_redis, notifier)
    status = json.loads(fake_redis.data[monitor_worker.STATUS_KEY])
    assert status["deploy"] is None
    assert "deploy_rollback" not in status["open_alert_keys"]
