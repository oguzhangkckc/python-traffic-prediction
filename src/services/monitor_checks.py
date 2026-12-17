"""monitor_system kontrollerinin eşik mantığı (saf fonksiyonlar; DB/Redis yok).

Her kontrol bir CheckResult döner: level=None koşulun normal olduğunu (açık alarm
varsa düzelme), level=warning/critical alarmı ifade eder.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from src.infrastructure.notify.base import Level, istanbul_time
from src.services.tkm_metrics import TkmSnapshot

DATA_STALE_AFTER = timedelta(minutes=10)
TKM_FROZEN_AFTER = timedelta(minutes=20)
TKM_MIN_SAMPLES = 30
TKM_DROP_RATIO = 0.5
TKM_MAX_SKIPPED_RATIO = 0.05
ARCHIVE_BACKLOG_WARNING = timedelta(hours=6)
ARCHIVE_BACKLOG_CRITICAL = timedelta(hours=72)
ARCHIVE_MAX_RETRY = 3
DISK_WARNING_PCT = 80.0
DISK_CRITICAL_PCT = 90.0
PREDICTIONS_STALE_AFTER = timedelta(hours=2)
SECRET_WARNING_DAYS = 30
SECRET_CRITICAL_DAYS = 7
SECRET_ENV_PREFIX = "SECRET_EXPIRY_"


@dataclass(frozen=True)
class CheckResult:
    key: str
    level: Level | None
    title: str
    detail: str = ""


def _ok(key: str, title: str) -> CheckResult:
    return CheckResult(key, None, title)


def _minutes(delta: timedelta) -> int:
    return int(delta.total_seconds() // 60)


def check_data_freshness(latest: datetime | None, now: datetime) -> CheckResult:
    key, title = "data_stale", "Canlı veri toplanmıyor"
    if latest is None:
        return CheckResult(key, Level.CRITICAL, title, "segment_traffic'te son 24 saatte kayıt yok.")
    age = now - latest
    if age > DATA_STALE_AFTER:
        return CheckResult(
            key, Level.CRITICAL, title,
            f"Son kayıt {_minutes(age)} dk önce ({istanbul_time(latest)}).",
        )
    return _ok(key, title)


def check_tkm_frozen(changed_at: datetime | None, now: datetime, data_fresh: bool) -> CheckResult:
    key, title = "tkm_frozen", "TKM verisi güncellenmiyor"
    # Toplama durmuşsa Date de değişmez; o durumu data_stale raporlar.
    if changed_at is None or not data_fresh:
        return _ok(key, title)
    age = now - changed_at
    if age > TKM_FROZEN_AFTER:
        return CheckResult(
            key, Level.WARNING, title,
            f"API cevap veriyor ama Date alanı {_minutes(age)} dk'dır aynı.",
        )
    return _ok(key, title)


def check_tkm_schema(snapshot: TkmSnapshot) -> CheckResult:
    key, title = "tkm_schema", "TKM yanıtı beklenmedik (format/kayıt sayısı)"
    count, skipped = snapshot.last_count, snapshot.last_skipped
    if count is None:
        return _ok(key, title)
    reasons = []
    total = count + (skipped or 0)
    if total and (skipped or 0) / total > TKM_MAX_SKIPPED_RATIO:
        reasons.append(f"atlanan kayıt oranı %{100 * (skipped or 0) / total:.1f} ({skipped}/{total})")
    median = snapshot.median_24h
    if len(snapshot.counts_24h) >= TKM_MIN_SAMPLES and median and count < TKM_DROP_RATIO * median:
        reasons.append(f"kayıt sayısı {count}, son 24 saatin medyanı {median:.0f}")
    if reasons:
        return CheckResult(key, Level.CRITICAL, title, "; ".join(reasons))
    return _ok(key, title)


def check_job_heartbeat(
    name: str,
    max_silence: timedelta,
    last_ok: datetime | None,
    last_err: datetime | None,
    worker_started: datetime | None,
    now: datetime,
    failing_since: datetime | None = None,
) -> CheckResult:
    key, title = f"job_stale:{name}", f"Job sessiz: {name}"
    if failing_since is not None:
        # Job başarısız oluyor: worker yeniden başlatmaları sessizliği sıfırlamasın.
        reference = last_ok or failing_since
    else:
        # Başarısızlık kaydı yoksa (ör. worker uzun süre kapalıydı) açılışta job'lara
        # çalışma fırsatı tanınır; o kesintiyi data_stale zaten raporladı.
        candidates = [t for t in (last_ok, worker_started) if t is not None]
        if not candidates:
            return _ok(key, title)
        reference = max(candidates)
    silence = now - reference
    if silence <= max_silence:
        return _ok(key, title)
    if reference == last_ok:
        since = f"son başarı {istanbul_time(reference)}"
    elif reference == failing_since:
        since = f"{istanbul_time(reference)}'den beri başarısız, hiç başarı kaydı yok"
    else:
        since = f"worker {istanbul_time(reference)} açıldığından beri başarı yok"
    err = f"; son hata {istanbul_time(last_err)}" if last_err and (not last_ok or last_err > last_ok) else ""
    level = Level.CRITICAL if silence > 2 * max_silence else Level.WARNING
    return CheckResult(
        key, level, title,
        f"{_minutes(silence)} dk'dır başarılı çalışmadı (izin verilen {_minutes(max_silence)} dk); {since}{err}.",
    )


@dataclass(frozen=True)
class ArchiveStats:
    """failed/retry/backlog yalnız DB'de verisi duran saatler (arşivleyicinin işi) üzerinden;
    verisi silinmiş ama arşivlenmemiş saatler recovery_pending; lost hiçbir kontrole girmez."""

    failed_count: int
    max_retry_unfinished: int
    oldest_unarchived: datetime | None  # DB'de verisi olan, arşivlenmemiş en eski saat
    recovery_pending: int = 0
    lost_count: int = 0

    def backlog(self, now: datetime) -> timedelta | None:
        oldest = self.oldest_unarchived
        return max(now - oldest, timedelta(0)) if oldest else None


def check_archive(stats: ArchiveStats, now: datetime) -> list[CheckResult]:
    results = []
    title = "Arşivde başarısız saat var"
    if stats.failed_count > 0:
        results.append(CheckResult(
            "archive_failed", Level.WARNING, title,
            f"archive_state'te {stats.failed_count} saat 'failed' durumunda.",
        ))
    else:
        results.append(_ok("archive_failed", title))

    title = "Arşiv geride kalıyor"
    backlog = stats.backlog(now)
    if backlog is not None and backlog > ARCHIVE_BACKLOG_WARNING:
        level = Level.CRITICAL if backlog > ARCHIVE_BACKLOG_CRITICAL else Level.WARNING
        results.append(CheckResult(
            "archive_backlog", level, title,
            f"En eski arşivlenmemiş saat {istanbul_time(stats.oldest_unarchived)} "  # type: ignore[arg-type]
            f"({backlog.total_seconds() / 3600:.1f} saat önce).",
        ))
    else:
        results.append(_ok("archive_backlog", title))

    title = "Arşiv yüklemesi tekrar tekrar başarısız"
    if stats.max_retry_unfinished > ARCHIVE_MAX_RETRY:
        results.append(CheckResult(
            "archive_retry", Level.CRITICAL, title,
            f"Arşivlenmemiş bir saat {stats.max_retry_unfinished} kez denendi.",
        ))
    else:
        results.append(_ok("archive_retry", title))

    title = "Arşiv kurtarma bekliyor"
    if stats.recovery_pending > 0:
        results.append(CheckResult(
            "archive_recovery_pending", Level.WARNING, title,
            f"{stats.recovery_pending} saatin DB'de verisi kalmamış ama B2'ye yüklenmemiş; recover_archive "
            "yerel kopyadan yüklüyor (yerel kopyası tutmayanlar elle karar bekler).",
        ))
    else:
        results.append(_ok("archive_recovery_pending", title))
    return results


def check_b2_access(probe: Mapping[str, Any] | None) -> CheckResult:
    """B2 erişim kontrolünün (6 saatte bir) son sonucu: yükleme remote'unda listeleme ve indirme
    remote'undan küçük bir dosya."""
    key, title = "b2_access", "B2 erişim sorunu"
    if not probe:
        return _ok(key, title)
    failed = [
        f"{label} ({probe.get(remote_key)}): {probe[err_key]}"
        for label, remote_key, err_key in (
            ("yükleme/listeleme", "upload_remote", "upload_error"),
            ("indirme", "download_remote", "download_error"),
        )
        if probe.get(err_key)
    ]
    if not failed:
        return _ok(key, title)
    return CheckResult(key, Level.WARNING, title, "B2'de yeni bir alan adı engellenmiş olabilir: " + "; ".join(failed))


def check_disk(used_pct: float, path: str, db_size_bytes: int | None = None) -> CheckResult:
    key, title = "disk", "Disk doluyor"
    db = f"; veritabanı {db_size_bytes / 1024**3:.2f} GB" if db_size_bytes is not None else ""
    detail = f"{path}: %{used_pct:.1f} dolu{db}."
    if used_pct >= DISK_CRITICAL_PCT:
        return CheckResult(key, Level.CRITICAL, title, detail)
    if used_pct >= DISK_WARNING_PCT:
        return CheckResult(key, Level.WARNING, title, detail)
    return _ok(key, title)


def check_predictions(latest_created: datetime | None, now: datetime) -> CheckResult:
    key, title = "predictions_stale", "Lokasyon tahminleri üretilmiyor"
    if latest_created is None:
        return CheckResult(key, Level.WARNING, title, "predictions tablosunda hiç kayıt yok.")
    age = now - latest_created
    if age > PREDICTIONS_STALE_AFTER:
        return CheckResult(
            key, Level.WARNING, title,
            f"Son tahmin {_minutes(age)} dk önce ({istanbul_time(latest_created)}).",
        )
    return _ok(key, title)


def check_predictions_degraded(
    data_ages: Mapping[str, timedelta | None], max_age: timedelta,
) -> CheckResult:
    """Eşlemeli lokasyonlardan son gerçek ölçümü max_age'den eski olanlar → tek uyarı.

    data_ages: lokasyon kodu → son ölçümün yaşı (None: pencerede hiç ölçüm yok).
    """
    key, title = "predictions_degraded", "Tahminler gerçek ölçüm olmadan üretiliyor"
    stale = sorted(code for code, age in data_ages.items() if age is None or age > max_age)
    if not stale:
        return _ok(key, title)

    def describe(code: str) -> str:
        age = data_ages[code]
        return f"{code} (hiç ölçüm yok)" if age is None else f"{code} ({age.total_seconds() / 3600:.1f} sa)"

    hours = int(max_age.total_seconds() // 3600)
    return CheckResult(
        key, Level.WARNING, title,
        f"{len(stale)} lokasyonda son gerçek ölçüm {hours} saatten eski: "
        f"{', '.join(describe(c) for c in stale)}. Bu lokasyonların tahminleri seasonal fallback "
        "ile, düşük güvenle (degraded) üretiliyor.",
    )


_SECRET_NAME = re.compile(rf"^{SECRET_ENV_PREFIX}([A-Z0-9_]+)$")


def check_secret_expiry(env: Mapping[str, str], today: date) -> list[CheckResult]:
    results = []
    for var, value in sorted(env.items()):
        match = _SECRET_NAME.match(var)
        if not match:
            continue
        name = match.group(1)
        key, title = f"secret_expiry:{name}", f"Sır süresi doluyor: {name}"
        try:
            expires = date.fromisoformat(value.strip())
        except ValueError:
            results.append(CheckResult(
                key, Level.WARNING, title, f"{var}='{value}' YYYY-MM-DD biçiminde değil."
            ))
            continue
        days = (expires - today).days
        if days <= SECRET_CRITICAL_DAYS:
            level = Level.CRITICAL
        elif days <= SECRET_WARNING_DAYS:
            level = Level.WARNING
        else:
            results.append(_ok(key, title))
            continue
        when = "süresi doldu" if days < 0 else f"{days} gün kaldı"
        results.append(CheckResult(key, level, title, f"{expires.isoformat()} — {when}."))
    return results


def check_calendar_package(
    year: int,
    package_available: bool,
    bayram_days: Mapping[str, Sequence[date]],
    expected: Sequence[str],
) -> CheckResult:
    key, title = "calendar_package", "holidays paketi güncellenmeli"
    if not package_available:
        return CheckResult(
            key, Level.WARNING, title,
            "holidays paketi yüklenemedi; takvim yalnız gömülü 2025-2027 listesiyle çalışıyor.",
        )
    missing = [name for name in expected if not bayram_days.get(name)]
    if missing:
        return CheckResult(
            key, Level.WARNING, title,
            f"{year} için {', '.join(missing)} tarihleri dönmüyor — requirements.txt/constraints.txt'te "
            "holidays sürümünü yükseltin; o güne kadar admin panelinden takvim istisnası girilebilir.",
        )
    return _ok(key, title)
