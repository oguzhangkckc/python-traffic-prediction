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
from src.infrastructure.rclone import AUTH, NOT_FOUND, QUOTA, QUOTA_MESSAGE, quota_resets_since
from src.services.b2_download_breaker import KEY_RENEWAL_DOC, QUOTA_CRITICAL_RESETS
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
# volatile-lru yalnız TTL'li anahtarları atar; TTL'siz olanlar (ARQ kuyruğu, heartbeat, alarm durumu,
# indirme kesicisi) maxmemory'yi doldurursa yazmalar reddedilir — dolmadan haber ver
REDIS_MEMORY_WARNING_RATIO = 0.70
REDIS_MEMORY_CRITICAL_RATIO = 0.85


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


CHUNK_BACKLOG_GRACE = timedelta(hours=48)


def check_chunk_backlog(oldest_start: datetime | None, count: int, retention_hours: int,
                        now: datetime) -> CheckResult:
    """Satırlar silinse de chunk düşmüyorsa (drop_chunks kırık) DB dosyası büyür: en eski chunk'ın yaşı."""
    title = "segment_traffic'te eski chunk birikiyor"
    if oldest_start is None or oldest_start >= now - timedelta(hours=retention_hours) - CHUNK_BACKLOG_GRACE:
        return _ok("archive_chunks", title)
    age_h = (now - oldest_start).total_seconds() / 3600
    return CheckResult(
        "archive_chunks", Level.WARNING, title,
        f"En eski chunk {istanbul_time(oldest_start)} ({age_h:.0f} saat önce), toplam {count} chunk; sınır "
        f"ARCHIVE_RETENTION_HOURS ({retention_hours}) + 48 sa. Chunk düşmeyince disk geri kazanılmaz: "
        "cleanup_archived_data logunda drop_chunks hatasına ve archive_drop_chunks alarmına bak. Arşiv geride "
        "kalıyorsa (archive_backlog) sebep o olabilir.",
    )


def check_b2_access(probe: Mapping[str, Any] | None, now: datetime | None = None) -> CheckResult:
    """B2 erişim kontrolünün (6 saatte bir) son sonucu: yükleme remote'unda listeleme ve indirme
    remote'undan küçük bir dosya. Hata sınıfı (rclone.classify_*) mesajı ve seviyeyi belirler:
    yetki → critical; kota → warning, iki 00:00 UTC sıfırlamasından sonra da sürüyorsa critical."""
    key, title = "b2_access", "B2 erişim sorunu"
    if not probe:
        return _ok(key, title)
    failed = [
        (f"{label} ({probe.get(remote_key)}): {probe[err_key]}", probe.get(kind_key))
        for label, remote_key, err_key, kind_key in (
            ("yükleme/listeleme", "upload_remote", "upload_error", "upload_kind"),
            ("indirme", "download_remote", "download_error", "download_kind"),
        )
        if probe.get(err_key)
    ]
    if not failed:
        return _ok(key, title)
    parts = "; ".join(text for text, _ in failed)
    kinds = {kind for _, kind in failed}
    if AUTH in kinds:
        return CheckResult(
            key, Level.CRITICAL, title,
            f"B2 anahtarı reddedildi (yetki hatası); anahtarı yenile: {KEY_RENEWAL_DOC}. {parts}",
        )
    if QUOTA in kinds:
        since = _parse_iso(probe.get("quota_since"))
        if since and now and quota_resets_since(since, now) >= QUOTA_CRITICAL_RESETS:
            return CheckResult(
                key, Level.CRITICAL, title,
                f"{QUOTA_MESSAGE} — {since:%Y-%m-%d %H:%M} UTC'den beri, iki sıfırlamadan sonra da dolu; "
                f"B2 panelinde Caps & Alerts sınırlarına bak. {parts}",
            )
        return CheckResult(key, Level.WARNING, title, f"{QUOTA_MESSAGE}: {parts}")
    if kinds == {NOT_FOUND}:
        return CheckResult(key, Level.WARNING, title, f"B2'de beklenen nesne bulunamadı: {parts}")
    return CheckResult(key, Level.WARNING, title, "B2'de yeni bir alan adı engellenmiş olabilir: " + parts)


def _parse_iso(raw: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(raw) if raw else None
    except (TypeError, ValueError):
        return None


RESTORE_DRILL_STALE_AFTER = timedelta(days=8)


def check_restore_drill(last_ok: datetime | None, watch_since: datetime | None, now: datetime) -> CheckResult:
    """Son başarılı geri yükleme tatbikatı 8 günden eskiyse warning. Hiç başarılı tatbikat yoksa süre
    izlemenin başladığı andan (ilk monitor turu) sayılır."""
    key, title = "restore_drill_stale", "Geri yükleme tatbikatı yapılmıyor"
    ref = last_ok or watch_since
    if ref is None or now - ref <= RESTORE_DRILL_STALE_AFTER:
        return _ok(key, title)
    since = f"son başarılı tatbikat {istanbul_time(last_ok)}" if last_ok else "hiç başarılı tatbikat yok"
    return CheckResult(
        key, Level.WARNING, title,
        f"{since} ({(now - ref).days} gün); restore_drill job'unun loglarına ve 'restore_drill_skipped' "
        "alarmına bak. Elle: python -m src.scripts.archive.restore_drill",
    )


def check_disk(used_pct: float, path: str, db_size_bytes: int | None = None) -> CheckResult:
    key, title = "disk", "Disk doluyor"
    db = f"; veritabanı {db_size_bytes / 1024**3:.2f} GB" if db_size_bytes is not None else ""
    detail = f"{path}: %{used_pct:.1f} dolu{db}."
    if used_pct >= DISK_CRITICAL_PCT:
        return CheckResult(key, Level.CRITICAL, title, detail)
    if used_pct >= DISK_WARNING_PCT:
        return CheckResult(key, Level.WARNING, title, detail)
    return _ok(key, title)


def check_segment_model(enabled: bool, version: str | None, artifacts_dir: str) -> CheckResult:
    key, title = "segfc_model", "Segment tahmin modeli yok"
    if not enabled or version:
        return _ok(key, title)
    return CheckResult(
        key, Level.WARNING, title,
        f"{artifacts_dir}/LATEST yok ya da gösterdiği sürümün meta.json'u yok; segment tahmini üretilmiyor "
        "(job'lar atlıyor). Artefaktı kopyalayıp etkinleştirin: docs/ops.md \"Segment tahmini\".",
    )


def check_segment_trainer(enabled: bool, reference: datetime | None, source: str, now: datetime,
                          stale_after: timedelta, last_status: str | None = None,
                          last_reason: str | None = None) -> CheckResult:
    """Son başarılı aylık trainer turu stale_after'dan eskiyse warning. Hiç tur yoksa referans aktif artefaktın
    oluşturulma anı (source="artifact"); artefakt da yoksa segfc_model zaten uyarır."""
    key, title = "segfc_trainer", "Segment trainer çalışmıyor"
    if not enabled or reference is None or now - reference <= stale_after:
        return _ok(key, title)
    since = (f"son başarılı tur {istanbul_time(reference)}" if source == "trainer"
             else f"hiç başarılı tur yok; aktif artefakt {istanbul_time(reference)} tarihli")
    last = f"; son tur: {last_status} — {(last_reason or '')[:200]}" if last_status and last_status != "tamam" else ""
    return CheckResult(
        key, Level.WARNING, title,
        f"{since} ({(now - reference).days} gün){last}. systemd: systemctl status traffic-segfc-trainer.timer; "
        "elle: docker compose -f docker-compose.prod.yml --profile train run --rm trainer (docs/ops.md "
        "\"Aylık trainer\").",
    )


def check_redis_memory(used: int | None, maxmemory: int | None, policy: str | None) -> CheckResult:
    key, title = "redis_memory", "Redis belleği dolmak üzere"
    if not used or not maxmemory:
        return _ok(key, title)
    ratio = used / maxmemory
    if ratio <= REDIS_MEMORY_WARNING_RATIO:
        return _ok(key, title)
    critical = ratio > REDIS_MEMORY_CRITICAL_RATIO
    threshold = REDIS_MEMORY_CRITICAL_RATIO if critical else REDIS_MEMORY_WARNING_RATIO
    return CheckResult(
        key, Level.CRITICAL if critical else Level.WARNING, title,
        f"used_memory {used / 2**20:.0f} MB / maxmemory {maxmemory / 2**20:.0f} MB (%{100 * ratio:.0f}, "
        f"eşik %{100 * threshold:.0f}); politika {policy or '?'}: heartbeat, alarm durumu ve kesici anahtarları da "
        "TTL'li, maxmemory'de onlar da atılabilir. Büyük anahtarlar: redis-cli --bigkeys (docs/ops.md).",
    )


def check_redis_evictions(evicted: int | None, previous: int | None) -> CheckResult:
    """INFO stats evicted_keys sayacı önceki ölçümden büyükse Redis anahtar atmıştır.

    Önceki ölçüm yoksa (ilk tur) ya da sayaç küçüldüyse (Redis yeniden başladı) yalnız taban alınır.
    """
    key, title = "redis_eviction", "Redis anahtar sildi (eviction)"
    if evicted is None or previous is None or evicted <= previous:
        return _ok(key, title)
    return CheckResult(
        key, Level.CRITICAL, title,
        f"Son ölçümden beri {evicted - previous} anahtar atıldı (toplam evicted_keys {evicted}). "
        "volatile-lru heartbeat, alarm durumu, B2 indirme kesicisi ve backfill işaretlerini de silebilir: "
        "job_stale alarmları yanlış olabilir, B2 indirme yolu süresi dolmadan yeniden açılmış olabilir. "
        "redis-cli INFO memory, "
        "redis-cli --bigkeys (docs/ops.md \"Redis belleği\").",
    )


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


def check_admin_credentials(problems: Sequence[str], source: str) -> CheckResult:
    """Faz 7.4: production'da admin parolası / JWT secret'ı varsayılan, boş ya da zayıf → critical (sorun sürdükçe
    açık kalır). source: "api" (api'nin raporu) ya da "worker" (rapor yokken worker'ın kendi ortamı)."""
    key, title = "admin_credentials", "Admin kimlik bilgileri güvensiz; admin girişi kapalı"
    if not problems:
        return _ok(key, title)
    where = "api raporu" if source == "api" else "api raporu yok, worker ortamı"
    return CheckResult(
        key, Level.CRITICAL, title,
        f"{'; '.join(problems)} ({where}). Admin girişi ve token doğrulaması 503 dönüyor, site etkilenmiyor. Değeri "
        "openssl rand ile üretip .env'e yaz, api'yi --force-recreate et (docs/ops.md \"Admin kimlik bilgileri\").",
    )


def check_download_remote(configured: str, remote: str, remote_type: str | None) -> CheckResult:
    """Faz 7.8: içerik indiren yollar ARCHIVE_DOWNLOAD_REMOTE'u kullanır; boşsa ya da native b2 tipindeyse tek nesne
    okuyan yollar (cat_file, copy_file) B2'nin f00X indirme host'una gider, o da BTK engelli."""
    key, title = "archive_download_remote", "B2 indirme remote'u engelli yola işaret ediyor"
    if configured.strip() and remote_type != "b2":
        return _ok(key, title)
    why = ("ARCHIVE_DOWNLOAD_REMOTE boş, indirme ARCHIVE_B2_REMOTE'a düşüyor" if not configured.strip()
           else f"ARCHIVE_DOWNLOAD_REMOTE={remote}")
    kind = f" (rclone tipi: {remote_type})" if remote_type else ""
    return CheckResult(
        key, Level.WARNING, title,
        f"{why}{kind}. Native b2 backend'i tek dosyayı f00X.backblazeb2.com'dan okur, Türkiye'den engelli: backfill, "
        "restore drill ve B2 erişim kontrolü indiremez. S3 endpoint'li salt okunur remote (ör. b2s3:traffic-archive) "
        "ver (docs/ops.md \"B2 indirme yolu\").",
    )


WORKER_MEMORY_WARNING_RATIO = 0.70
WORKER_MEMORY_CRITICAL_RATIO = 0.85


def check_worker_memory(used: int | None, limit: int | None) -> CheckResult:
    """Worker konteynerinin cgroup belleği (page cache'in geri kazanılabilir kısmı hariç, docker stats gibi) /
    memory.max. Sınır yoksa (memory.max = max) ya da cgroup okunamıyorsa kontrol yok."""
    key, title = "worker_memory", "Worker belleği sınıra yaklaşıyor"
    if not used or not limit:
        return _ok(key, title)
    ratio = used / limit
    if ratio <= WORKER_MEMORY_WARNING_RATIO:
        return _ok(key, title)
    critical = ratio > WORKER_MEMORY_CRITICAL_RATIO
    threshold = WORKER_MEMORY_CRITICAL_RATIO if critical else WORKER_MEMORY_WARNING_RATIO
    return CheckResult(
        key, Level.CRITICAL if critical else Level.WARNING, title,
        f"{used / 2**20:.0f} MB / {limit / 2**20:.0f} MB (%{100 * ratio:.0f}, eşik %{100 * threshold:.0f}). Sınırda "
        "konteyner OOM ile ölür (önce retrain alt süreci). docker stats traffic_worker; günlük tepeler "
        "monitor:status worker_memory.peaks (docs/ops.md \"Bellek bütçesi (Pi)\").",
    )


DISK_FORECAST_DAYS = 14
DISK_FORECAST_MIN_SAMPLES = 4


def check_disk_forecast(samples: Sequence[tuple[date, float, int | None]], path: str) -> CheckResult:
    """Günlük disk doluluk örneklerinin (gün, %, DB baytı) doğrusal eğilimi DISK_FORECAST_DAYS içinde
    DISK_CRITICAL_PCT'ye ulaşıyorsa warning. En az DISK_FORECAST_MIN_SAMPLES gün gerekir; zaten eşikteyse disk
    kontrolü critical verdiği için burada susulur."""
    key, title = "disk_forecast", "Disk dolma tahmini"
    pts = sorted(samples)
    if len(pts) < DISK_FORECAST_MIN_SAMPLES:
        return _ok(key, title)
    slope, intercept = _linear_fit([(d - pts[0][0]).days for d, _, _ in pts], [p for _, p, _ in pts])
    last_day, last_pct, _ = pts[-1]
    if slope <= 0 or last_pct >= DISK_CRITICAL_PCT:
        return _ok(key, title)
    x_last = (last_day - pts[0][0]).days
    days_to = (DISK_CRITICAL_PCT - (intercept + slope * x_last)) / slope
    if days_to > DISK_FORECAST_DAYS:
        return _ok(key, title)
    db = [(d, b) for d, _, b in pts if b is not None]
    db_txt = ""
    if len(db) >= 2 and db[-1][0] > db[0][0]:
        per_day = (db[-1][1] - db[0][1]) / (db[-1][0] - db[0][0]).days
        db_txt = f"; veritabanı {db[-1][1] / 1024**3:.2f} GB, günde {per_day / 1024**2:+.0f} MB"
    reach = last_day + timedelta(days=max(days_to, 0))
    return CheckResult(
        key, Level.WARNING, title,
        f"{path}: %{last_pct:.1f} dolu, son {len(pts)} günde günde %{slope:+.2f}; bu eğilimle ~{reach.isoformat()} "
        f"(~{max(days_to, 0):.0f} gün) %{DISK_CRITICAL_PCT:.0f}'a ulaşır{db_txt}. Büyüyen tabloya bak: "
        "hypertable_size / chunk birikimi (archive_chunks), retention tablosu docs/ops.md \"Saklama süreleri\".",
    )


def _linear_fit(xs: Sequence[float], ys: Sequence[float]) -> tuple[float, float]:
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return 0.0, my
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx
    return slope, my - slope * mx


DEPLOY_REASONS = {
    "up": "konteynerler başlamadı (migrate ya da compose up)",
    "smoke": "smoke test geçmedi",
    "worker": "worker çalışmıyor",
}
DEPLOY_DOC = 'docs/ops.md "Deploy ve geri dönüş"'


def check_last_deploy(record: Mapping[str, Any] | None) -> CheckResult:
    """Faz 7.6: deploy betiği (deploy/deploy.sh) sonucu Redis deploy:last'e yazar. Geri dönüş warning, geri dönüşün de
    olmaması critical; sonraki başarılı deploy kaydı ezer, alarm kapanır."""
    key, title = "deploy_rollback", "Son deploy geri döndürüldü"
    status = (record or {}).get("status")
    if status not in ("rolled_back", "rollback_failed", "failed"):
        return _ok(key, title)
    tag = record.get("tag") or record.get("sha") or "?"
    reason = DEPLOY_REASONS.get(record.get("reason") or "", record.get("reason") or "sebep bilinmiyor")
    at = _parse_iso(record.get("at"))
    when = f" ({istanbul_time(at)})" if at else ""
    if status == "rolled_back":
        return CheckResult(
            key, Level.WARNING, title,
            f"{tag}: {reason}; {record.get('rollback')} etiketine dönüldü{when}. Site önceki sürümde çalışıyor. "
            f"Düzeltip yeniden deploy et; sonraki başarılı deploy alarmı kapatır ({DEPLOY_DOC}).",
        )
    if status == "rollback_failed":
        return CheckResult(
            key, Level.CRITICAL, "Deploy ve geri dönüşü başarısız",
            f"{tag}: {reason}; {record.get('rollback')} etiketine dönüldü ama smoke test yine geçmedi{when}. "
            f"Pi'de konteyner durumuna ve loglara bak ({DEPLOY_DOC}).",
        )
    return CheckResult(
        key, Level.CRITICAL, "Deploy başarısız, dönülecek sürüm yok",
        f"{tag}: {reason}{when}; .deploy_state'te önceki etiket yok. Pi'de konteyner durumuna bak ({DEPLOY_DOC}).",
    )


def _parse_iso(raw: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")) if raw else None
    except ValueError:
        return None
