"""B2/rclone hata sınıfları (plan 4.3 kalanı + 4.6): sınıflandırma, devre kesici, yükleme ve arşiv turu."""

from __future__ import annotations

import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from config.settings import ArchiveSettings
from src.infrastructure import rclone
from src.infrastructure.rclone import (
    AUTH,
    NETWORK,
    NOT_FOUND,
    OTHER,
    QUOTA,
    QUOTA_MESSAGE,
    RcloneError,
    classify_exception,
    classify_failure,
    classify_rclone_error,
)
from src.services.b2_download_breaker import OPEN_UNTIL_KEY, QUOTA_SINCE_KEY, REASON_KEY, DownloadBreaker

UTC = timezone.utc
NOW = datetime(2026, 12, 16, 2, 25, tzinfo=UTC)
RCLONE = shutil.which("rclone")

# 2026-12-17'de Mac'teki ingest-b2'nin aldığı gerçek çıktılar (rclone v1.73.5, S3 yolu)
BODILESS_403 = (
    '2026/12/17 14:28:51 CRITICAL: Failed to create file system for "b2s3:traffic-archive/segment_traffic": '
    "operation error S3: HeadObject, https response error StatusCode: 403, RequestID: 63467f6a45185e04, "
    "HostID: aN3wx6TJPMoc0vTixNShmDjnYZKRjE2X8, api error Forbidden: Forbidden"
)
CAP_EXCEEDED_S3 = (
    "2026/12/17 14:29:39 NOTICE: Failed to cat: operation error S3: GetObject, https response error "
    "StatusCode: 403, RequestID: 14a7fbe8c0788f27, HostID: aNyUxMzKyMqM0oTj0NbZmOjkFZPNjJ2VS, api error "
    "AccessDenied: Cannot download file, download bandwidth or transaction (Class B) cap exceeded. See the "
    "Caps & Alerts page to increase your cap."
)
CAP_EXCEEDED_NATIVE = (
    "2026/12/17 03:10:12 ERROR : segment_traffic_2026-12-16_02.parquet: Failed to copy: Transaction cap "
    "exceeded. See the Caps & Alerts page to increase your cap. (403 transaction_cap_exceeded)"
)
BAD_AUTH_401 = (
    '2026/12/17 03:10:12 CRITICAL: Failed to create file system for "b2:traffic-archive": failed to authorize '
    "account: failed to authenticate: The application key ID is invalid (401 bad_auth_token)"
)
INVALID_KEY_S3 = (
    "2026/12/17 03:10:12 ERROR : : error listing: operation error S3: ListObjectsV2, https response error "
    "StatusCode: 403, RequestID: 1f2e3d4c5b6a7980, HostID: aBcD401EfGh, api error InvalidAccessKeyId: "
    "Malformed Access Key Id"
)
IO_TIMEOUT = (
    "2026/12/16 02:25:31 ERROR : segment_traffic: error reading source root directory: RequestError: send "
    'request failed\ncaused by: Get "https://f003.backblazeb2.com/file/traffic-archive/x": dial tcp '
    "45.11.36.16:443: i/o timeout"
)
# uploader'ın stats satırı: "401 B" bir durum kodu değildir
STATS_401_BYTES = (
    "Transferred:   \t      401 B / 401 B, 100%, 0 B/s, ETA -\n"
    "2026/12/16 03:10:44 ERROR : manifest.json: Failed to copy: context deadline exceeded"
)
STATS_401_BYTES_OTHER = (
    "Transferred:   \t      401 B / 401 B, 100%, 0 B/s, ETA -\n"
    "2026/12/16 03:10:44 ERROR : manifest.json: Failed to copy: unexpected response checksum"
)
ACCESS_DENIED_WITH_TEXT = (
    "operation error S3: GetObject, https response error StatusCode: 403, RequestID: 1, HostID: 2, "
    "api error AccessDenied: not entitled"
)


@pytest.mark.parametrize(
    ("stderr", "rc", "listing_ok", "kind"),
    [
        (BODILESS_403, 1, None, OTHER),
        (BODILESS_403, 1, True, QUOTA),
        (BODILESS_403, 1, False, AUTH),
        (CAP_EXCEEDED_S3, 1, None, QUOTA),
        (CAP_EXCEEDED_S3, 1, False, QUOTA),
        (CAP_EXCEEDED_NATIVE, 1, None, QUOTA),
        ("Failed to copy: (403 download_cap_exceeded)", 1, None, QUOTA),
        (BAD_AUTH_401, 1, None, AUTH),
        ("failed to authenticate: (401 expired_auth_token)", 1, None, AUTH),
        (INVALID_KEY_S3, 1, None, AUTH),
        ("api error SignatureDoesNotMatch: The request signature we calculated does not match", 1, None, AUTH),
        (IO_TIMEOUT, 1, None, NETWORK),
        ("zaman aşımı", None, None, NETWORK),
        (STATS_401_BYTES, 1, None, NETWORK),
        (STATS_401_BYTES_OTHER, 1, None, OTHER),
        ("2026/12/16 ERROR : directory not found", 3, None, NOT_FOUND),
        ("api error NoSuchKey: The specified key does not exist.", 1, None, NOT_FOUND),
        (ACCESS_DENIED_WITH_TEXT, 1, None, OTHER),
        (ACCESS_DENIED_WITH_TEXT, 1, True, OTHER),
        (ACCESS_DENIED_WITH_TEXT, 1, False, AUTH),
        (b"api error Forbidden: Forbidden", 1, True, QUOTA),
    ],
)
def test_classify_rclone_error(stderr, rc, listing_ok, kind):
    assert classify_rclone_error(stderr, rc, listing_ok=listing_ok) == kind


def test_bare_403_or_access_denied_alone_is_never_auth_without_listing():
    for text in ("StatusCode: 403", "api error AccessDenied: Access Denied", BODILESS_403):
        assert classify_rclone_error(text, 1) != AUTH


def test_classify_exception_walks_the_cause_chain():
    cause = subprocess.CalledProcessError(1, ["rclone"], output=CAP_EXCEEDED_NATIVE, stderr=CAP_EXCEEDED_NATIVE)
    try:
        try:
            raise cause
        except subprocess.CalledProcessError as exc:
            raise RuntimeError("rclone upload_dir başarısız (3 deneme)") from exc
    except RuntimeError as wrapped:
        assert classify_exception(wrapped) == QUOTA
    assert classify_exception(subprocess.TimeoutExpired(["rclone"], 30)) == NETWORK
    assert classify_exception(RcloneError("rclone cat başarısız (exit 1)", 1, BAD_AUTH_401)) == AUTH


class ReadTimeoutError(Exception):        # urllib3 / requests'teki ad; modül import edilmeden tanınır
    pass


class ReadTimeout(ReadTimeoutError):
    pass


def test_python_timeouts_and_connection_errors_are_network_not_other():
    ssl_timeout = TimeoutError("_ssl.c:1001: The handshake operation timed out")
    assert classify_exception(ssl_timeout) == NETWORK
    assert classify_exception(ReadTimeout("HTTPSConnectionPool(host='x'): Read timed out")) == NETWORK
    assert classify_exception(ConnectionResetError(54, "Connection reset by peer")) == NETWORK
    assert classify_exception(ValueError("parquet bozuk")) == OTHER

    # rclone hatası işlenirken Python'da el sıkışma zaman aşımı: en dıştaki istisna belirler
    try:
        try:
            raise RcloneError("rclone copy başarısız (exit 1): beklenmeyen", 1, "beklenmeyen çıktı")
        except RcloneError:
            raise TimeoutError("_ssl.c:1001: The handshake operation timed out") from None
    except TimeoutError as exc:
        assert classify_exception(exc) == NETWORK
    # rclone çıktısı sınıfı söylüyorsa (kota) Python tarafındaki zincir onu ezmez
    assert classify_exception(RcloneError("x", 1, CAP_EXCEEDED_NATIVE)) == QUOTA


def test_btk_hint_for_python_errors_only_on_native_host():
    native = ReadTimeoutError("HTTPSConnectionPool(host='f003.backblazeb2.com', port=443): Read timed out")
    assert rclone.exception_hint(native) == rclone.NATIVE_HOST_HINT
    s3 = ReadTimeoutError("HTTPSConnectionPool(host='s3.eu-central-003.backblazeb2.com'): Read timed out")
    assert rclone.exception_hint(s3) is None
    assert rclone.exception_hint(TimeoutError("_ssl.c:1001: The handshake operation timed out")) is None
    assert rclone.error_hint("Get https://f003.backblazeb2.com/b2api/x: dial tcp: i/o timeout", 1) == (
        rclone.NATIVE_HOST_HINT)


def _settings(tmp_path: Path, **overrides) -> ArchiveSettings:
    config = tmp_path / "rclone.conf"
    config.touch()
    values = dict(rclone_bin=RCLONE or "rclone", rclone_config=str(config), b2_remote=str(tmp_path / "remote"))
    values.update(overrides)
    return ArchiveSettings(_env_file=None, **values)


@pytest.mark.skipif(RCLONE is None, reason="rclone kurulu değil")
def test_bodiless_403_with_working_listing_is_quota(tmp_path):
    """Kabul kriteri: listeleme çalışırken gövdesiz 403 → kota."""
    settings = _settings(tmp_path)
    (tmp_path / "remote" / "segment_traffic").mkdir(parents=True)
    exc = RcloneError("rclone copyto başarısız (exit 1)", 1, BODILESS_403)
    assert classify_failure(settings, exc, str(tmp_path / "remote" / "segment_traffic")) == QUOTA
    # klasörün olmaması da listelemenin çalıştığını gösterir
    assert classify_failure(settings, exc, str(tmp_path / "remote" / "yok")) == QUOTA


def test_bodiless_403_with_failing_listing_is_auth(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    calls = []

    def fake_run(cmd, capture_output, text, timeout):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, "", BODILESS_403.replace("HeadObject", "ListObjectsV2"))

    monkeypatch.setattr(rclone.subprocess, "run", fake_run)
    exc = RcloneError("rclone copyto başarısız (exit 1)", 1, BODILESS_403)
    assert classify_failure(settings, exc, "b2s3:traffic-archive/segment_traffic") == AUTH
    assert calls and "lsf" in calls[0]


def test_listing_quota_and_timeout(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    exc = RcloneError("rclone copyto başarısız (exit 1)", 1, BODILESS_403)

    def quota_run(cmd, capture_output, text, timeout):
        return subprocess.CompletedProcess(cmd, 1, "", CAP_EXCEEDED_NATIVE)

    monkeypatch.setattr(rclone.subprocess, "run", quota_run)
    assert classify_failure(settings, exc, "b2:x") == QUOTA

    def slow_run(cmd, capture_output, text, timeout):
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(rclone.subprocess, "run", slow_run)
    assert rclone.listing_check(settings, "b2:x") == NETWORK
    assert classify_failure(settings, exc, "b2:x") == OTHER


def test_classify_failure_skips_listing_when_text_is_enough(tmp_path, monkeypatch):
    def no_run(*args, **kwargs):
        raise AssertionError("listeleme gerekmemeliydi")

    monkeypatch.setattr(rclone.subprocess, "run", no_run)
    settings = _settings(tmp_path)
    assert classify_failure(settings, RcloneError("x", 1, CAP_EXCEEDED_S3), "b2:x") == QUOTA
    assert classify_failure(settings, RcloneError("x", 1, IO_TIMEOUT), "b2:x") == NETWORK
    assert classify_failure(settings, RcloneError("x", 1, BAD_AUTH_401), "b2:x") == AUTH


def test_quota_reset_helpers():
    assert rclone.next_quota_reset(NOW) == datetime(2026, 12, 17, tzinfo=UTC)
    assert rclone.next_quota_reset(datetime(2026, 12, 16, 23, 59, tzinfo=UTC)) == datetime(2026, 12, 17, tzinfo=UTC)
    assert rclone.quota_resets_since(NOW, NOW + timedelta(hours=20)) == 0
    assert rclone.quota_resets_since(NOW, datetime(2026, 12, 17, 0, 30, tzinfo=UTC)) == 1
    assert rclone.quota_resets_since(NOW, datetime(2026, 12, 18, 0, 0, tzinfo=UTC)) == 2


# ── Devre kesici ──────────────────────────────────────────────────────────────


class Events:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    async def __call__(self, level: str, title: str, detail: str) -> None:
        self.sent.append((level, title, detail))


async def test_quota_closes_until_next_midnight_with_quota_message(fake_redis):
    events = Events()
    breaker = DownloadBreaker(fake_redis, NOW, events)
    assert await breaker.record_failure(CAP_EXCEEDED_S3, QUOTA) is True
    assert await breaker.open_until() == datetime(2026, 12, 17, tzinfo=UTC)
    assert await breaker.open_reason() == QUOTA
    [(level, title, detail)] = events.sent
    assert (level, title) == ("warning", "B2 günlük kotası doldu")
    assert QUOTA_MESSAGE in detail and "2026-12-17 00:00 UTC" in detail

    after_reset = DownloadBreaker(fake_redis, datetime(2026, 12, 17, 0, 5, tzinfo=UTC), events)
    assert not await after_reset.is_open()
    await after_reset.record_failure(CAP_EXCEEDED_S3, QUOTA)
    assert events.sent[-1][0] == "warning"

    two_resets = DownloadBreaker(fake_redis, datetime(2026, 12, 18, 0, 5, tzinfo=UTC), events)
    await two_resets.record_failure(CAP_EXCEEDED_S3, QUOTA)
    level, title, detail = events.sent[-1]
    assert (level, title) == ("critical", "B2 kotası iki sıfırlamadan sonra da dolu")
    assert "2026-12-16 02:25 UTC'den beri" in detail

    await two_resets.record_success()
    for key in (OPEN_UNTIL_KEY, REASON_KEY, QUOTA_SINCE_KEY):
        assert key not in fake_redis.data


async def test_auth_closes_at_once_with_critical(fake_redis):
    events = Events()
    breaker = DownloadBreaker(fake_redis, NOW, events)
    assert await breaker.record_failure(BAD_AUTH_401, AUTH) is True
    assert await breaker.open_until() == NOW + timedelta(hours=24)
    assert await breaker.open_reason() == AUTH
    [(level, title, detail)] = events.sent
    assert (level, title) == ("critical", "B2 indirme anahtarı reddedildi")
    assert "docs/ops.md" in detail


async def test_not_found_is_not_a_path_failure_and_network_clears_quota_since(fake_redis):
    events = Events()
    breaker = DownloadBreaker(fake_redis, NOW, events)
    for _ in range(3):
        assert await breaker.record_failure("directory not found", NOT_FOUND) is False
    assert not await breaker.is_open() and events.sent == []

    await fake_redis.set(QUOTA_SINCE_KEY, NOW.isoformat())
    assert await breaker.record_failure(IO_TIMEOUT, NETWORK) is False
    assert QUOTA_SINCE_KEY not in fake_redis.data
    assert await breaker.record_failure(IO_TIMEOUT, NETWORK) is True
    [(level, title, detail)] = events.sent
    assert (level, title) == ("warning", "B2 indirme yolu 24 saat kapatıldı")
    assert "BTK" in detail and await breaker.open_reason() == NETWORK


# ── Yükleme ve arşiv turu ────────────────────────────────────────────────────


@pytest.fixture
def no_sleep(monkeypatch):
    from src.scripts.archive import uploader

    async def instant(_seconds):
        return None

    monkeypatch.setattr(uploader.asyncio, "sleep", instant)


@pytest.mark.parametrize(("stderr", "kind"), [(CAP_EXCEEDED_NATIVE, QUOTA), (BAD_AUTH_401, AUTH)])
async def test_upload_does_not_retry_quota_or_auth(tmp_path, monkeypatch, no_sleep, stderr, kind):
    from src.scripts.archive import uploader

    calls = []

    async def failing_run(cmd, timeout):
        calls.append(cmd)
        raise subprocess.CalledProcessError(1, cmd, output=stderr, stderr=stderr)

    monkeypatch.setattr(uploader, "_run", failing_run)
    with pytest.raises(uploader.B2RejectedError) as err:
        await uploader.upload_dir(tmp_path, "b2:traffic-archive/x", _settings(tmp_path))
    assert len(calls) == 1 and err.value.kind == kind
    assert classify_exception(err.value) == kind


async def test_upload_retries_network_errors_three_times(tmp_path, monkeypatch, no_sleep):
    from src.scripts.archive import uploader

    calls = []

    async def failing_run(cmd, timeout):
        calls.append(cmd)
        raise subprocess.CalledProcessError(1, cmd, output=IO_TIMEOUT, stderr=IO_TIMEOUT)

    monkeypatch.setattr(uploader, "_run", failing_run)
    local = tmp_path / "a.parquet"
    local.write_bytes(b"x")
    with pytest.raises(RuntimeError, match="3 deneme") as err:
        await uploader.upload_file(local, "b2:traffic-archive/x", _settings(tmp_path))
    assert len(calls) == 3
    assert rclone.NATIVE_HOST_HINT in str(err.value)


# 2026-12-18 Pi: write_daily_manifest'in tek dosya yüklemesi (rclone copy <dosya> b2:…/daily_manifests)
HEAD_NATIVE_RESET = (
    "2026/12/18 00:20:41 ERROR : 2026-12-17.json: Failed to copy: failed to HEAD for download: Head "
    '"https://f003.backblazeb2.com/file/traffic-archive/daily_manifests/2026-12-17.json": read tcp '
    "172.29.0.13:51234->45.11.36.16:443: read: connection reset by peer"
)
S3_RESET = (
    'ERROR : x: Failed to copy: Get "https://s3.eu-central-003.backblazeb2.com/traffic-archive/x": '
    "read: connection reset by peer"
)


@pytest.mark.parametrize("stderr", [HEAD_NATIVE_RESET, IO_TIMEOUT])
def test_native_download_host_network_error_gets_btk_hint_and_stays_network(stderr):
    assert classify_rclone_error(stderr, 1) == NETWORK
    assert rclone.error_hint(stderr, 1) == rclone.NATIVE_HOST_HINT
    assert rclone.with_hint("mesaj", stderr, 1) == f"mesaj — {rclone.NATIVE_HOST_HINT}"


@pytest.mark.parametrize("stderr", [S3_RESET, CAP_EXCEEDED_NATIVE, BAD_AUTH_401])
def test_hint_only_for_native_host_network_errors(stderr):
    assert rclone.error_hint(stderr, 1) is None
    assert rclone.with_hint("mesaj", stderr, 1) == "mesaj"


def test_rclone_error_messages_carry_the_hint(tmp_path, monkeypatch):
    def failed(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, "", HEAD_NATIVE_RESET)

    monkeypatch.setattr(rclone.subprocess, "run", failed)
    with pytest.raises(RcloneError) as err:
        rclone.copy_file(_settings(tmp_path), "b2:traffic-archive/daily_manifests/x.json", tmp_path / "x.json")
    assert rclone.NATIVE_HOST_HINT in str(err.value)
    assert classify_exception(err.value) == NETWORK


HOUR = datetime(2026, 11, 13, 11, 0, tzinfo=UTC)


@pytest.mark.parametrize(("error", "retry"), [(CAP_EXCEEDED_NATIVE, 0), (IO_TIMEOUT, 1)])
async def test_pipeline_quota_failure_does_not_count_retry(tmp_path, fake_archive, monkeypatch, error, retry):
    from types import SimpleNamespace

    from src.scripts.archive import pipeline

    async def fake_export(session, hour_bucket, dest_path, row_group_size, compression):
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(b"parquet")
        return SimpleNamespace(row_count=10, file_size_bytes=7)

    async def rejected_upload(local_dir, b2_dir, settings):
        raise RcloneError("rclone upload_dir başarısız", 1, error)

    monkeypatch.setattr(pipeline, "export_segment_traffic", fake_export)
    monkeypatch.setattr(pipeline, "upload_dir", rejected_upload)
    fake_archive.data_hours.add(HOUR)
    settings = _settings(tmp_path, local_dir=tmp_path / "exports")
    with pytest.raises(RcloneError):
        await pipeline.archive_one_hour(fake_archive.session(), settings, HOUR)
    row = fake_archive.rows[HOUR]
    assert row.status == "failed" and row.retry_count == retry
    assert row.error.startswith(QUOTA_MESSAGE) is (retry == 0)


async def test_probe_classifies_download_403_with_working_listing_as_quota(tmp_path, monkeypatch):
    from src.services import monitor_worker
    from src.services.monitor_checks import check_b2_access

    settings = _settings(tmp_path, b2_remote="b2:traffic-archive", download_remote="b2s3:traffic-archive")
    listing: list[str | None] = [None]

    def cat(settings, path, timeout):
        raise RcloneError("rclone cat başarısız (exit 1): api error Forbidden: Forbidden", 1, BODILESS_403)

    monkeypatch.setattr(rclone, "list_top_dirs", lambda settings, remote, timeout: ["segment_traffic"])
    monkeypatch.setattr(rclone, "cat_file", cat)
    monkeypatch.setattr(rclone, "listing_check", lambda settings, path: listing[0])

    probe = await monitor_worker.probe_b2_access(settings, HOUR, NOW)
    assert probe["download_kind"] == QUOTA and probe["quota_since"] == NOW.isoformat()
    assert "upload_kind" not in probe
    assert check_b2_access(probe, NOW).detail.startswith("B2 günlük kotası doldu")

    later = NOW + timedelta(hours=6)
    again = await monitor_worker.probe_b2_access(settings, HOUR, later, previous=probe)
    assert again["quota_since"] == NOW.isoformat()

    listing[0] = AUTH
    auth = await monitor_worker.probe_b2_access(settings, HOUR, later, previous=again)
    assert auth["download_kind"] == AUTH and "quota_since" not in auth


async def test_probe_upload_listing_403_is_auth(tmp_path, monkeypatch):
    from src.services import monitor_worker

    settings = _settings(tmp_path, b2_remote="b2:traffic-archive", download_remote="b2s3:traffic-archive")

    def lsf(settings, remote, timeout):
        raise RcloneError("rclone lsf başarısız (exit 1)", 1, INVALID_KEY_S3.replace("InvalidAccessKeyId: "
                          "Malformed Access Key Id", "Forbidden: Forbidden"))

    monkeypatch.setattr(rclone, "list_top_dirs", lsf)
    probe = await monitor_worker.probe_b2_access(settings, None, NOW)
    assert probe["upload_kind"] == AUTH and probe["download_skipped"]


@pytest.mark.parametrize(("error", "quota"), [(CAP_EXCEEDED_NATIVE, True), (BAD_AUTH_401, False)])
async def test_archive_round_stops_on_quota_or_auth_and_forces_b2_probe(
    fake_archive, fake_redis, monkeypatch, error, quota
):
    from types import SimpleNamespace

    from src.services import archive_worker
    from src.services.monitor_worker import B2_ACCESS_KEY

    attempts = []

    async def rejected(session, settings, hour):
        attempts.append(hour)
        raise RcloneError("rclone upload_dir başarısız", 1, error)

    async def redis_getter():
        return fake_redis

    settings = SimpleNamespace(archive=ArchiveSettings(_env_file=None, max_catchup_hours=5, hour_lag=1))
    monkeypatch.setattr("config.settings.get_settings", lambda: settings)
    monkeypatch.setattr("src.infrastructure.database.connection.AsyncSessionLocal", fake_archive.session)
    monkeypatch.setattr("src.scripts.archive.pipeline.archive_one_hour", rejected)
    monkeypatch.setattr("src.infrastructure.cache.redis_manager.get_redis", redis_getter)
    fake_archive.now = HOUR + timedelta(hours=6, minutes=10)
    monkeypatch.setattr(archive_worker, "_utcnow", lambda: fake_archive.now)
    fake_archive.data_hours.update(HOUR + timedelta(hours=i) for i in range(6))
    await fake_redis.set(B2_ACCESS_KEY, "{}")

    result = await archive_worker.archive_segment_traffic({})
    assert len(attempts) == 1
    assert B2_ACCESS_KEY not in fake_redis.data
    if quota:
        assert result["skipped"] == QUOTA_MESSAGE
    else:
        assert result is False
