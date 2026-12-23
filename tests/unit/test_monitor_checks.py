"""monitor_system eşik mantığı (saf fonksiyonlar)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from src.infrastructure.notify.base import Level
from src.services.monitor_checks import (
    ArchiveStats,
    check_archive,
    check_b2_access,
    check_restore_drill,
    check_calendar_package,
    check_chunk_backlog,
    check_data_freshness,
    check_disk,
    check_job_heartbeat,
    check_last_deploy,
    check_predictions,
    check_predictions_degraded,
    check_redis_evictions,
    check_redis_memory,
    check_secret_expiry,
    check_tkm_frozen,
    check_tkm_schema,
)
from src.services.tkm_metrics import TkmSnapshot

NOW = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)


def ago(**kwargs: float) -> datetime:
    return NOW - timedelta(**kwargs)


@pytest.mark.parametrize(
    ("latest", "level"),
    [(ago(minutes=2), None), (ago(minutes=10), None), (ago(minutes=11), Level.CRITICAL), (None, Level.CRITICAL)],
)
def test_data_freshness(latest, level):
    result = check_data_freshness(latest, NOW)
    assert result.key == "data_stale" and result.level == level


def test_tkm_frozen_thresholds():
    assert check_tkm_frozen(ago(minutes=19), NOW, data_fresh=True).level is None
    assert check_tkm_frozen(ago(minutes=21), NOW, data_fresh=True).level is Level.WARNING
    assert check_tkm_frozen(None, NOW, data_fresh=True).level is None


def test_tkm_frozen_suppressed_when_collection_stopped():
    assert check_tkm_frozen(ago(hours=3), NOW, data_fresh=False).level is None


def _snapshot(count, skipped=0, history=()):
    return TkmSnapshot(
        last_count=count, last_skipped=skipped, last_collected_at=NOW,
        counts_24h=list(history), data_date_changed_at=NOW,
    )


def test_tkm_schema_ok_without_data():
    assert check_tkm_schema(_snapshot(None)).level is None


def test_tkm_schema_skipped_ratio():
    assert check_tkm_schema(_snapshot(12000, skipped=600)).level is None  # %4.8
    result = check_tkm_schema(_snapshot(11000, skipped=1000))  # %8.3
    assert result.level is Level.CRITICAL and "atlanan" in result.detail


def test_tkm_schema_count_drop_vs_24h_median():
    history = [12000] * 40
    assert check_tkm_schema(_snapshot(6100, history=history)).level is None
    result = check_tkm_schema(_snapshot(5900, history=history))
    assert result.level is Level.CRITICAL and "medyan" in result.detail


def test_tkm_schema_needs_enough_history():
    assert check_tkm_schema(_snapshot(10, history=[12000] * 5)).level is None


SILENCE = timedelta(minutes=10)


def test_heartbeat_ok_warning_critical():
    assert check_job_heartbeat("j", SILENCE, ago(minutes=9), None, None, NOW).level is None
    assert check_job_heartbeat("j", SILENCE, ago(minutes=15), None, None, NOW).level is Level.WARNING
    result = check_job_heartbeat("j", SILENCE, ago(minutes=25), ago(minutes=1), None, NOW)
    assert result.level is Level.CRITICAL
    assert result.key == "job_stale:j" and "son hata" in result.detail


def test_heartbeat_never_succeeded_uses_worker_start():
    assert check_job_heartbeat("j", SILENCE, None, None, None, NOW).level is None
    assert check_job_heartbeat("j", SILENCE, None, None, ago(minutes=5), NOW).level is None
    result = check_job_heartbeat("j", SILENCE, None, None, ago(minutes=12), NOW)
    assert result.level is Level.WARNING and "açıldığından" in result.detail


def test_heartbeat_grace_after_worker_restart():
    # Worker 3 gün kapalıydı ve yeni açıldı, başarısızlık kaydı yok: eski last_ok yüzünden
    # anında alarm üretme.
    assert check_job_heartbeat("j", SILENCE, ago(days=3), None, ago(minutes=2), NOW).level is None
    assert check_job_heartbeat(
        "j", SILENCE, ago(days=3), None, ago(minutes=2), NOW, failing_since=None
    ).level is None


WEEKLY = timedelta(days=8)
DEC = datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc)  # haftalık job'un son başarısı


@pytest.mark.parametrize(
    ("day", "level"),
    [(9, Level.WARNING), (12, Level.WARNING), (15, Level.WARNING), (17, Level.CRITICAL), (20, Level.CRITICAL)],
)
def test_failing_weekly_job_not_masked_by_frequent_restarts(day, level):
    # Review senaryosu: son başarı 1 Aralık, 8 Aralık'ta başarısız, worker her ≤3 günde bir
    # yeniden başlıyor (son açılış kontrolden 1 saat önce).
    now = datetime(2026, 12, day, 12, 0, tzinfo=timezone.utc)
    failing_since = datetime(2026, 12, 8, 4, 0, tzinfo=timezone.utc)
    result = check_job_heartbeat(
        "sync_segment_geometry", WEEKLY, DEC, failing_since, now - timedelta(hours=1), now,
        failing_since=failing_since,
    )
    assert result.level is level
    assert "son başarı 01.12.2026" in result.detail


def test_failing_job_without_any_success_alarms_despite_restarts():
    failing_since = ago(minutes=12)
    result = check_job_heartbeat(
        "j", SILENCE, None, ago(minutes=1), ago(minutes=3), NOW, failing_since=failing_since
    )
    assert result.level is Level.WARNING and "hiç başarı kaydı yok" in result.detail
    assert check_job_heartbeat(
        "j", SILENCE, None, ago(minutes=1), ago(minutes=3), NOW, failing_since=ago(minutes=21)
    ).level is Level.CRITICAL
    assert check_job_heartbeat(
        "j", SILENCE, None, ago(minutes=1), ago(minutes=3), NOW, failing_since=ago(minutes=9)
    ).level is None


def _archive(failed=0, retry=0, oldest_unarchived=None, recovery_pending=0, lost=0):
    return ArchiveStats(failed, retry, oldest_unarchived, recovery_pending, lost)


def _by_key(results):
    return {r.key: r.level for r in results}


def test_archive_healthy():
    levels = _by_key(check_archive(_archive(oldest_unarchived=ago(hours=1)), NOW))
    assert levels == {
        "archive_failed": None, "archive_backlog": None, "archive_retry": None,
        "archive_recovery_pending": None,
    }


def test_archive_failed_and_retry():
    levels = _by_key(check_archive(_archive(failed=2, retry=4, oldest_unarchived=ago(hours=3)), NOW))
    assert levels["archive_failed"] is Level.WARNING
    assert levels["archive_retry"] is Level.CRITICAL
    assert levels["archive_backlog"] is None


@pytest.mark.parametrize(
    ("oldest", "level"),
    [(ago(hours=5), None), (ago(hours=8), Level.WARNING), (ago(hours=80), Level.CRITICAL)],
)
def test_archive_backlog_from_oldest_unarchived_hour_with_data(oldest, level):
    stats = _archive(oldest_unarchived=oldest)
    assert _by_key(check_archive(stats, NOW))["archive_backlog"] is level
    assert stats.backlog(NOW) == NOW - oldest


def test_archive_without_unarchived_data_has_no_backlog():
    assert _archive().backlog(NOW) is None
    assert _by_key(check_archive(_archive(), NOW))["archive_backlog"] is None


@pytest.mark.parametrize("age_hours,level", [
    (None, None),
    (72, None),                      # sınırda: 24 + 48 sa
    (73, Level.WARNING),
    (14 * 24, Level.WARNING),        # Pi 2026-12-21: 2026-12-07'den beri 332 chunk
])
def test_chunk_backlog_warns_when_oldest_chunk_older_than_retention_plus_48h(age_hours, level):
    oldest = None if age_hours is None else NOW - timedelta(hours=age_hours)
    result = check_chunk_backlog(oldest, 332, 24, NOW)
    assert result.key == "archive_chunks" and result.level is level
    if level:
        assert "332 chunk" in result.detail and "ARCHIVE_RETENTION_HOURS (24) + 48 sa" in result.detail


def test_recovery_pending_is_a_separate_warning_and_lost_enters_no_check():
    results = {r.key: r for r in check_archive(_archive(recovery_pending=285, lost=40), NOW)}
    assert {k: r.level for k, r in results.items()} == {
        "archive_failed": None, "archive_backlog": None, "archive_retry": None,
        "archive_recovery_pending": Level.WARNING,
    }
    detail = results["archive_recovery_pending"].detail
    assert "285 saat" in detail and "recover_archive" in detail

    assert set(_by_key(check_archive(_archive(lost=325), NOW)).values()) == {None}


def test_b2_access_check():
    assert check_b2_access(None).level is None
    ok = {"upload_remote": "b2:traffic-archive", "download_remote": "b2s3:traffic-archive",
          "upload_error": None, "download_error": None}
    assert check_b2_access(ok).level is None

    result = check_b2_access({**ok, "download_error": "zaman aşımı (30 sn)"})
    assert result.key == "b2_access" and result.level is Level.WARNING
    assert result.detail.startswith(
        "B2'de yeni bir alan adı engellenmiş olabilir: indirme (b2s3:traffic-archive)"
    )

    both = check_b2_access({**ok, "upload_error": "exit 1", "download_error": "exit 3"})
    assert "yükleme/listeleme (b2:traffic-archive): exit 1" in both.detail
    assert "indirme (b2s3:traffic-archive): exit 3" in both.detail


def test_b2_access_check_by_error_class():
    ok = {"upload_remote": "b2:traffic-archive", "download_remote": "b2s3:traffic-archive",
          "upload_error": None, "download_error": None}
    forbidden = "rclone cat başarısız (exit 1): api error Forbidden: Forbidden"

    quota = check_b2_access({**ok, "download_error": forbidden, "download_kind": "quota",
                             "quota_since": NOW.isoformat()}, NOW)
    assert quota.level is Level.WARNING
    assert quota.detail.startswith(
        "B2 günlük kotası doldu (00:00 UTC'de sıfırlanır; Caps & Alerts): indirme (b2s3:traffic-archive)"
    )
    one_reset = check_b2_access({**ok, "download_error": forbidden, "download_kind": "quota",
                                 "quota_since": (NOW - timedelta(days=1)).isoformat()}, NOW)
    assert one_reset.level is Level.WARNING
    two_resets = check_b2_access({**ok, "upload_error": "transaction_cap_exceeded", "upload_kind": "quota",
                                  "quota_since": (NOW - timedelta(days=2)).isoformat()}, NOW)
    assert two_resets.level is Level.CRITICAL and "iki sıfırlamadan sonra da dolu" in two_resets.detail

    auth = check_b2_access({**ok, "upload_error": "(401 bad_auth_token)", "upload_kind": "auth",
                            "download_error": forbidden, "download_kind": "quota"}, NOW)
    assert auth.level is Level.CRITICAL
    assert auth.detail.startswith("B2 anahtarı reddedildi") and "docs/ops.md" in auth.detail

    missing = check_b2_access({**ok, "download_error": "exit 3", "download_kind": "not_found"}, NOW)
    assert missing.level is Level.WARNING and missing.detail.startswith("B2'de beklenen nesne bulunamadı")
    network = check_b2_access({**ok, "download_error": "i/o timeout", "download_kind": "network"}, NOW)
    assert network.detail.startswith("B2'de yeni bir alan adı engellenmiş olabilir")


def test_restore_drill_staleness():
    assert check_restore_drill(None, None, NOW).level is None
    assert check_restore_drill(None, NOW - timedelta(days=8), NOW).level is None
    never = check_restore_drill(None, NOW - timedelta(days=8, hours=1), NOW)
    assert never.key == "restore_drill_stale" and never.level is Level.WARNING
    assert "hiç başarılı tatbikat yok" in never.detail
    assert check_restore_drill(NOW - timedelta(days=7), NOW - timedelta(days=30), NOW).level is None
    stale = check_restore_drill(NOW - timedelta(days=9), NOW - timedelta(days=30), NOW)
    assert stale.level is Level.WARNING and "9 gün" in stale.detail


@pytest.mark.parametrize(("pct", "level"), [(79.9, None), (80, Level.WARNING), (90, Level.CRITICAL)])
def test_disk(pct, level):
    result = check_disk(pct, "/var/lib/traffic-archive", 3 * 1024**3)
    assert result.key == "disk" and result.level is level
    if level is not None:
        assert "%" in result.detail and "3.00 GB" in result.detail


def test_predictions():
    assert check_predictions(ago(minutes=90), NOW).level is None
    assert check_predictions(ago(hours=3), NOW).level is Level.WARNING
    assert check_predictions(None, NOW).level is Level.WARNING


def test_secret_expiry_levels():
    today = date(2026, 12, 16)
    env = {
        "SECRET_EXPIRY_FAR": "2027-06-01",
        "SECRET_EXPIRY_SOON": "2027-01-10",      # 25 gün
        "SECRET_EXPIRY_URGENT": "2026-12-20",    # 4 gün
        "SECRET_EXPIRY_GONE": "2026-12-01",
        "SECRET_EXPIRY_BAD": "01.02.2027",
        "PATH": "/usr/bin",
        "SECRET_EXPIRY_": "2027-01-01",
    }
    results = {r.key: r for r in check_secret_expiry(env, today)}
    assert set(results) == {
        "secret_expiry:FAR", "secret_expiry:SOON", "secret_expiry:URGENT",
        "secret_expiry:GONE", "secret_expiry:BAD",
    }
    assert results["secret_expiry:FAR"].level is None
    assert results["secret_expiry:SOON"].level is Level.WARNING
    assert results["secret_expiry:URGENT"].level is Level.CRITICAL
    assert results["secret_expiry:GONE"].level is Level.CRITICAL
    assert "süresi doldu" in results["secret_expiry:GONE"].detail
    assert results["secret_expiry:BAD"].level is Level.WARNING


def test_secret_expiry_boundaries():
    today = date(2026, 12, 16)
    levels = {
        r.key: r.level
        for r in check_secret_expiry(
            {"SECRET_EXPIRY_A": "2027-01-15", "SECRET_EXPIRY_B": "2027-01-16",
             "SECRET_EXPIRY_C": "2026-12-23", "SECRET_EXPIRY_D": "2026-12-24"},
            today,
        )
    }
    assert levels == {
        "secret_expiry:A": Level.WARNING,   # 30 gün
        "secret_expiry:B": None,            # 31 gün
        "secret_expiry:C": Level.CRITICAL,  # 7 gün
        "secret_expiry:D": Level.WARNING,   # 8 gün
    }


EXPECTED_BAYRAMS = ("Ramazan Bayramı", "Kurban Bayramı")


def test_calendar_package_ok():
    bayrams = {"Ramazan Bayramı": (date(2027, 3, 9),), "Kurban Bayramı": (date(2027, 5, 16),)}
    result = check_calendar_package(2027, True, bayrams, EXPECTED_BAYRAMS)
    assert result.key == "calendar_package" and result.level is None


def test_calendar_package_missing_bayram_warns():
    result = check_calendar_package(2027, True, {"Ramazan Bayramı": (date(2027, 3, 9),)}, EXPECTED_BAYRAMS)
    assert result.level is Level.WARNING
    assert result.title == "holidays paketi güncellenmeli"
    assert "2027" in result.detail and "Kurban Bayramı" in result.detail


def test_calendar_package_unavailable_warns():
    result = check_calendar_package(2027, False, {}, EXPECTED_BAYRAMS)
    assert result.level is Level.WARNING and "yüklenemedi" in result.detail



def test_predictions_degraded_lists_only_stale_locations():
    max_age = timedelta(hours=3)
    assert check_predictions_degraded({}, max_age).level is None
    assert check_predictions_degraded({"A": timedelta(hours=3)}, max_age).level is None
    result = check_predictions_degraded(
        {"B": timedelta(hours=3, minutes=1), "A": None, "C": timedelta(minutes=50)}, max_age,
    )
    assert result.key == "predictions_degraded"
    assert result.level is Level.WARNING
    assert result.detail.startswith("2 lokasyonda son gerçek ölçüm 3 saatten eski: A (hiç ölçüm yok), B (3.0 sa).")
    assert "C" not in result.detail.split(":")[1]


def test_redis_memory_critical_above_85_percent():
    mb = 2**20
    assert check_redis_memory(400 * mb, 512 * mb, "volatile-lru").level is Level.WARNING
    assert check_redis_memory(435 * mb, 512 * mb, "volatile-lru").level is Level.WARNING
    result = check_redis_memory(436 * mb, 512 * mb, "volatile-lru")
    assert result.level is Level.CRITICAL and "eşik %85" in result.detail


@pytest.mark.parametrize(
    ("evicted", "previous", "level"),
    [(0, None, None), (5, 5, None), (2, 7, None), (None, 3, None), (8, 5, Level.CRITICAL)],
)
def test_redis_evictions(evicted, previous, level):
    result = check_redis_evictions(evicted, previous)
    assert result.key == "redis_eviction" and result.level is level
    if level:
        assert result.title == "Redis anahtar sildi (eviction)"
        assert "3 anahtar atıldı (toplam evicted_keys 8)" in result.detail


# ── Faz 7a ────────────────────────────────────────────────────────────────────

def test_admin_credentials_check_is_critical_with_source():
    from src.services.monitor_checks import check_admin_credentials

    assert check_admin_credentials([], "api").level is None
    r = check_admin_credentials(["ADMIN_PASSWORD boş"], "api")
    assert r.key == "admin_credentials" and r.level is Level.CRITICAL
    assert "ADMIN_PASSWORD boş (api raporu)" in r.detail and "--force-recreate" in r.detail
    assert "worker ortamı" in check_admin_credentials(["x"], "worker").detail


@pytest.mark.parametrize("configured, remote, rtype, warns", [
    ("b2s3:traffic-archive", "b2s3:traffic-archive", "s3", False),
    ("b2s3:traffic-archive", "b2s3:traffic-archive", None, False),   # tip okunamadı: susar
    ("", "b2:traffic-archive", "b2", True),                           # boş → b2_remote'a düşer
    ("", "b2:traffic-archive", None, True),
    ("b2:traffic-archive", "b2:traffic-archive", "b2", True),         # native b2
])
def test_download_remote_check(configured, remote, rtype, warns):
    from src.services.monitor_checks import check_download_remote

    r = check_download_remote(configured, remote, rtype)
    assert r.key == "archive_download_remote"
    assert (r.level is Level.WARNING) is warns


def test_worker_memory_thresholds():
    from src.services.monitor_checks import check_worker_memory

    limit = 1000
    assert check_worker_memory(700, limit).level is None
    assert check_worker_memory(701, limit).level is Level.WARNING
    assert check_worker_memory(850, limit).level is Level.WARNING
    r = check_worker_memory(851, limit)
    assert r.level is Level.CRITICAL and "eşik %85" in r.detail
    assert check_worker_memory(None, limit).level is None
    assert check_worker_memory(900, None).level is None


def _samples(start: date, pcts, db=None):
    return [(start + timedelta(days=i), p, (db[i] if db else None)) for i, p in enumerate(pcts)]


def test_disk_forecast_needs_enough_rising_samples():
    from src.services.monitor_checks import check_disk_forecast

    d0 = date(2026, 12, 1)
    assert check_disk_forecast(_samples(d0, [50, 60, 70]), "/d").level is None           # 3 örnek az
    assert check_disk_forecast(_samples(d0, [60, 59, 60, 58, 59]), "/d").level is None    # düz / düşüş
    assert check_disk_forecast(_samples(d0, [40, 41, 42, 43, 44]), "/d").level is None    # günde %1: 46 gün
    assert check_disk_forecast(_samples(d0, [80, 84, 88, 92]), "/d").level is None        # zaten %90+: disk alarmı


def test_disk_forecast_warns_within_14_days_with_db_growth():
    from src.services.monitor_checks import check_disk_forecast

    d0 = date(2026, 12, 1)
    db = [g * 1024**3 for g in (10, 11, 12, 13, 14)]
    # Günde %2: son gün %58, %90'a 16 gün → uyarı yok
    r = check_disk_forecast(_samples(d0, [50, 52, 54, 56, 58], db), "/var/lib/traffic-archive")
    assert r.key == "disk_forecast" and r.level is None
    # Günde %3: ~10,7 gün → uyarı; tarih ve DB büyümesi mesajda
    r2 = check_disk_forecast(_samples(d0, [46, 49, 52, 55, 58], db), "/d")
    assert r2.level is Level.WARNING and "~2026-12-15" in r2.detail and "günde +1024 MB" in r2.detail
    assert "günde %+3.00" in r2.detail


@pytest.mark.parametrize("record", [None, {}, {"status": "ok", "tag": "sha-1111111"}])
def test_last_deploy_ok_or_missing_is_quiet(record):
    assert check_last_deploy(record).level is None


def test_last_deploy_rolled_back_warns_with_target_and_reason():
    r = check_last_deploy({"tag": "sha-2222222", "status": "rolled_back", "rollback": "sha-1111111",
                           "reason": "smoke", "at": "2026-12-22T09:00:00Z"})
    assert (r.key, r.level) == ("deploy_rollback", Level.WARNING)
    assert "sha-2222222: smoke test geçmedi; sha-1111111 etiketine dönüldü (22.12.2026 12:00)" in r.detail
    assert "Deploy ve geri dönüş" in r.detail


@pytest.mark.parametrize("status,title", [
    ("rollback_failed", "Deploy ve geri dönüşü başarısız"),
    ("failed", "Deploy başarısız, dönülecek sürüm yok"),
])
def test_last_deploy_without_working_version_is_critical(status, title):
    r = check_last_deploy({"tag": "sha-2222222", "status": status, "rollback": "sha-1111111", "reason": "up"})
    assert (r.key, r.level, r.title) == ("deploy_rollback", Level.CRITICAL, title)
    assert "konteynerler başlamadı" in r.detail
