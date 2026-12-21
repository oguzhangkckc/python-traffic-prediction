"""Archive ARQ job'ları.

archive_segment_traffic     — her saat :10 — export+upload+verify; önce en yeni saat, başarısızlar geri çekilmeli
cleanup_archived_data       — her saat :30 — verified saatleri DB'den temizle + yerel kopya tutma süresi
enforce_retention_backstop  — her saat :40 — 10 günden eski saatler yalnız verified/yerel kopyalıysa silinir
recover_archive             — her saat :50 — DB'de verisi kalmamış saatleri yerel kopyadan B2'ye (ilk tur dry-run)
write_daily_manifest        — her gece 00:20 — günlük özet manifest
backup_schema_metadata      — her pazar 03:00 — şema + küçük tablolar + traffic_measurements (tkm_segment) → backups/
restore_drill               — her gün 04:00 — Pazar (ya da önceki tur atlandıysa) bir arşiv saatini indirip doğrular

B2 kota/yetki hatası arşiv turlarını durdurur (kalan saatleri denemek aynı hatayı tekrarlar) ve B2 erişim
kontrolünü bir sonraki monitor turuna öne çeker; kota hatası retry sayacını artırmaz.

Tüm job'lar job_manager.py'de kayıtlıdır.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

TABLE = "segment_traffic"
HOUR = timedelta(hours=1)
RECOVERY_DRY_RUN_KEY = "archive:recovery:dry_run_at"
BACKSTOP_ALERT_KEY = "archive_backstop_blocked"
DROP_CHUNKS_ALERT_KEY = "archive_drop_chunks"
DROP_CHUNKS_ALERT_TITLE = "drop_chunks başarısız; disk geri kazanılmıyor"


def _utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)


async def _alerts(settings):
    from src.infrastructure.cache.redis_manager import get_redis
    from src.services.monitor_worker import build_alert_manager

    redis = await get_redis()
    return redis, build_alert_manager(redis, settings)


def _event_sender(alerts):
    from src.infrastructure.notify import Level

    async def send(level: str, title: str, detail: str) -> None:
        await alerts.notify_event(Level(level), title, detail)

    return send


async def _force_b2_probe() -> None:
    from src.infrastructure.cache.redis_manager import get_redis
    from src.services.monitor_worker import B2_ACCESS_KEY

    try:
        await (await get_redis()).delete(B2_ACCESS_KEY)
    except Exception as exc:
        logger.warning("B2 erişim kontrolü öne çekilemedi: %s", type(exc).__name__)


def _disk_pct_fn(settings):
    from src.services.monitor_worker import disk_used_pct

    return lambda: disk_used_pct(settings.monitor.disk_path)

# Catch-up döngüsü için graceful wall-clock bütçesi (saniye).
# ARQ job_timeout=900s; tek bir takılı saat 3×300s upload retry ile tüm bütçeyi
# yiyip job'u mid-transaction HARD-KILL ettiriyordu (CancelledError → tutarsız state).
# Bu yumuşak sınır, job_timeout'tan önce temiz çıkmayı garanti eder; kalan saatler
# bir sonraki cron run'da işlenir.
_CATCHUP_BUDGET_SECONDS = 600


async def archive_segment_traffic(ctx: dict) -> bool | None:
    """Bir önceki saati ve geride kalmış saatleri arşivler.

    Her tur önce vadesi gelmiş en yeni saat, kalan bütçeyle en eskiler (scheduling.select_hours);
    başarısız saatler retry_count'a göre geri çekilir, yeni saatleri bloklamaz. Yalnız DB'de verisi
    olan aralığa bakar; verisi silinmiş saatler recover_archive'ın işidir.
    Bu turda denenen saatlerin hepsi başarısızsa False döner (kısmi başarı True).
    """
    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.infrastructure.rclone import AUTH, KIND_LABELS, QUOTA, QUOTA_MESSAGE, classify_exception
    from src.scripts.archive import state as arc_state
    from src.scripts.archive.pipeline import archive_one_hour
    from src.scripts.archive.scheduling import HourState, select_hours

    settings = get_settings()
    if not settings.archive.enabled:
        logger.info("archive_segment_traffic: ARCHIVE_ENABLED=false, atlandı")
        return None

    now = _utcnow()
    cutoff = (now - timedelta(hours=settings.archive.hour_lag)).replace(
        minute=0, second=0, microsecond=0
    )

    async with AsyncSessionLocal() as session:
        oldest = await arc_state.oldest_data_hour(session, TABLE, cutoff + HOUR)
        lo = min(oldest, cutoff) if oldest is not None else cutoff
        rows = await arc_state.list_states(session, TABLE, lo, cutoff)

    states = []
    hour = lo
    while hour <= cutoff:
        row = rows.get(hour)
        states.append(
            HourState(hour, row.status, row.retry_count or 0, row.last_attempt_at) if row else HourState(hour)
        )
        hour += HOUR
    hours_to_process = select_hours(states, now, settings.archive.max_catchup_hours)
    if not hours_to_process:
        logger.info("archive_segment_traffic: vadesi gelmiş saat yok (bekleyenler geri çekilmede)")
        return True

    if len(hours_to_process) > 1:
        logger.info(
            "archive_segment_traffic: %d saat işlenecek (önce en yeni %s, sonra %s)",
            len(hours_to_process),
            hours_to_process[0].isoformat(),
            ", ".join(h.isoformat() for h in hours_to_process[1:]),
        )

    loop = asyncio.get_event_loop()
    started = loop.time()
    attempted = failed = 0
    stopped = None
    for hour in hours_to_process:
        # Graceful bütçe: job_timeout'a (900s) çarpıp hard-kill olmadan temiz çık.
        elapsed = loop.time() - started
        if elapsed > _CATCHUP_BUDGET_SECONDS:
            logger.warning(
                "archive_segment_traffic: %.0fs bütçe doldu — kalan saatler "
                "sonraki run'a bırakıldı (%s'den itibaren)",
                elapsed,
                hour.isoformat(),
            )
            break
        attempted += 1
        try:
            async with AsyncSessionLocal() as session:
                await archive_one_hour(session, settings.archive, hour)
        except Exception as exc:
            failed += 1
            logger.error(
                "archive_segment_traffic: %s işlenemedi — %s — sonraki run'a bırakıldı",
                hour.isoformat(),
                exc,
            )
            kind = classify_exception(exc)
            if kind in (QUOTA, AUTH):
                stopped = kind
                logger.warning(
                    "archive_segment_traffic: B2 %s hatası — tur durduruldu, kalan saatler sonraki run'a",
                    KIND_LABELS[kind],
                )
                break
            # Bu saat mark_failed ile işaretlendi; diğer saatlere devam et
            continue

        # DB ve B2'ye nefes ver
        await asyncio.sleep(0.5)

    if stopped is not None:
        await _force_b2_probe()
        if stopped == AUTH:
            return False
        return {"skipped": QUOTA_MESSAGE, "attempted": attempted, "failed": failed}
    return not (attempted and failed == attempted)


async def cleanup_archived_data(ctx: dict) -> bool | None:
    """status='verified' olan ve retention süresi dolmuş saatleri DB'den temizler.

    Temizlenemeyen saat kalırsa ya da drop_chunks başarısızsa False döner.

    Önce drop_chunks ile toplu fiziksel silme dener (anında disk alanı açar).
    Arşivlenmemiş saatlerden oluşan boşluklar varsa o saatler için satır DELETE'e
    düşülür — böylece yarım arşivlenmiş veri asla kaybolmaz. drop_chunks hatasında da
    satırlar silinir ama chunk dosyaları kalır (1 saatlik chunk'a yeni veri gelmez, alan
    geri dönmez): warning alarm (archive_drop_chunks); ilk başarılı drop'ta düzelir ve
    biriken boş chunk'lar da düşer.
    """
    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.scripts.archive import state as arc_state
    from src.scripts.archive.local_copies import prune_local_copies

    settings = get_settings()
    if not settings.archive.enabled:
        return

    now = _utcnow()
    before = now - timedelta(hours=settings.archive.retention_hours)

    async with AsyncSessionLocal() as session:
        hours = await arc_state.list_verified_unclean(session, TABLE, before)
        # drop_chunks için güvenli üst sınır: tablodaki en eski arşivlenmemiş saat.
        # Bu saatten önce biten tüm chunk'lar güvenle kaldırılabilir.
        safe_boundary = await arc_state.oldest_unarchived_hour(session, TABLE, before)

    outcome = await _clean_db_hours(hours, safe_boundary) if hours else CleanOutcome()
    if outcome.drop_attempted:
        await _report_drop_chunks(settings, outcome.drop_error)
    ok = outcome.rows_ok and outcome.drop_error is None

    try:
        pruned = await prune_local_copies(AsyncSessionLocal, settings.archive, now, _disk_pct_fn(settings))
    except Exception:
        logger.exception("cleanup_archived_data: yerel kopya budaması başarısız")
        return False
    if pruned.expired or pruned.early:
        logger.info("cleanup_archived_data: yerel kopya — %s", pruned.as_dict())
    return ok


@dataclass
class CleanOutcome:
    rows_ok: bool = True
    drop_attempted: bool = False
    drop_error: str | None = None


async def _report_drop_chunks(settings, error: str | None) -> None:
    from src.infrastructure.notify import Level

    try:
        _, alerts = await _alerts(settings)
        if error is None:
            await alerts.resolve(DROP_CHUNKS_ALERT_KEY)
        else:
            await alerts.fire(
                DROP_CHUNKS_ALERT_KEY, Level.WARNING, DROP_CHUNKS_ALERT_TITLE,
                "cleanup_archived_data satırları DELETE ile siliyor ama segment_traffic chunk'ları kalıyor; "
                f"DB dosyası küçülmüyor. Hata: {error[:300]}",
            )
    except Exception as exc:
        logger.warning("cleanup_archived_data: drop_chunks alarmı gönderilemedi: %s", type(exc).__name__)


async def _clean_db_hours(hours: list[datetime], safe_boundary: datetime | None) -> CleanOutcome:
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.scripts.archive import state as arc_state
    from src.scripts.archive.cleanup import delete_archived_rows, drop_chunks_before

    logger.info("cleanup_archived_data: %d saat temizlenecek", len(hours))

    # safe_boundary: arşivlenmemiş ilk saat → ondan önceki chunk'lar güvenli
    # safe_boundary=None → tüm veriler arşivlenmiş, hepsi drop edilebilir
    if safe_boundary is not None:
        drop_hours = [h for h in hours if h < safe_boundary]
        fallback_hours = [h for h in hours if h >= safe_boundary]
    else:
        drop_hours = hours
        fallback_hours = []

    outcome = CleanOutcome(drop_attempted=bool(drop_hours))
    # ── Toplu drop_chunks (TimescaleDB chunk fiziksel silme) ─────────────────
    if drop_hours:
        older_than = max(drop_hours) + timedelta(hours=1)
        try:
            async with AsyncSessionLocal() as session:
                n_chunks = await drop_chunks_before(session, TABLE, older_than)
                for hour in drop_hours:
                    await arc_state.mark_cleaned(session, TABLE, hour)
                await session.commit()
            logger.info(
                "cleanup_archived_data: drop_chunks — %d chunk kaldırıldı "
                "(older_than=%s, %d saat)",
                n_chunks,
                older_than.isoformat(),
                len(drop_hours),
            )
        except Exception as exc:
            logger.error(
                "cleanup_archived_data: drop_chunks başarısız (%s) — "
                "satır DELETE'e geçiliyor",
                exc,
            )
            outcome.drop_error = f"{type(exc).__name__}: {exc}"
            # drop_chunks hatası durumunda tüm saatler için satır DELETE yap
            fallback_hours = hours

    # ── Fallback: satır DELETE (arşiv boşluğu veya drop_chunks hatası) ───────
    failed = 0
    for hour in fallback_hours:
        try:
            async with AsyncSessionLocal() as session:
                deleted = await delete_archived_rows(session, TABLE, hour)
                await session.commit()
            logger.info(
                "cleanup_archived_data: %s — %d satır silindi (row-delete)",
                hour.isoformat(),
                deleted,
            )
        except Exception as exc:
            failed += 1
            logger.error(
                "cleanup_archived_data: %s temizlenemedi — %s", hour.isoformat(), exc
            )
    outcome.rows_ok = failed == 0
    return outcome


async def enforce_retention_backstop(ctx: dict) -> dict | bool | None:
    """ARCHIVE_BACKSTOP_DAYS günden eski saatleri yalnız verified ya da yerel kopyalıysa siler; diskte
    acil durum yolu. Silinemeyen saat kalırsa critical alarm (archive_backstop_blocked)."""
    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.infrastructure.notify import Level
    from src.scripts.archive.backstop import run_backstop
    from src.scripts.archive.recovery import summarize_hours

    settings = get_settings()
    if not settings.archive.enabled:
        return None
    _, alerts = await _alerts(settings)
    try:
        report = await run_backstop(AsyncSessionLocal, settings.archive, _utcnow(), _disk_pct_fn(settings))
    except Exception:
        logger.exception("enforce_retention_backstop başarısız")
        return False

    title = "Arşivlenmemiş eski veri silinemiyor"
    if report.blocked:
        await alerts.fire(
            BACKSTOP_ALERT_KEY, Level.CRITICAL, title,
            f"{settings.archive.backstop_days} günden eski {len(report.blocked)} saat ne B2'de doğrulanmış ne de "
            f"geçerli yerel kopyası var; silinmedi, disk dolabilir. {summarize_hours(report.blocked, max_ranges=4)}",
        )
    else:
        await alerts.resolve(BACKSTOP_ALERT_KEY)
    if report.emergency_lost:
        await alerts.notify_event(
            Level.CRITICAL, "Disk acil durumu: arşivlenmemiş veri silindi",
            f"Disk %{report.disk_pct:.1f}; export edilemeyen saatler kalıcı kayboldu ('lost'): "
            f"{summarize_hours(report.emergency_lost)}",
        )
    elif report.emergency:
        await alerts.notify_event(
            Level.WARNING, "Disk acil durumu: eski saatler DB'den silindi",
            f"Disk %{report.disk_pct:.1f} > %{settings.archive.emergency_disk_pct:.0f}; "
            f"{len(report.deleted)} saat silindi ({len(report.emergency_exported)} tanesi önce yerel "
            "parquet'e alındı; recover_archive B2'ye yükleyecek).",
        )
    if report.drop_error:
        # Çözülmesi cleanup_archived_data'nın bir sonraki başarılı drop'una kalır
        await alerts.fire(
            DROP_CHUNKS_ALERT_KEY, Level.WARNING, DROP_CHUNKS_ALERT_TITLE,
            "Disk acil durum yolu satırları sildi ama chunk'ları düşüremedi; disk boşalmıyor. "
            f"Hata: {report.drop_error[:300]}",
        )
    logger.info("enforce_retention_backstop: %s", report.as_dict())
    return report.as_dict()


async def recover_archive(ctx: dict) -> dict | bool | None:
    """DB'de verisi kalmamış arşivlenmemiş saatleri yerel kopyadan B2'ye yükler; kopyası ve B2 nesnesi
    olmayanları 'lost' yapar. Bir ortamda ilk tur yalnız rapor (dry-run) gönderir."""
    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.infrastructure.rclone import QUOTA
    from src.scripts.archive.recovery import run_recovery

    settings = get_settings()
    if not settings.archive.enabled or not settings.archive.recovery_enabled:
        return None
    redis, alerts = await _alerts(settings)
    now = _utcnow()
    first = not await redis.exists(RECOVERY_DRY_RUN_KEY)
    try:
        report = await run_recovery(
            AsyncSessionLocal, settings.archive, now, dry_run=first, notify_event=_event_sender(alerts)
        )
    except Exception:
        logger.exception("recover_archive başarısız")
        return False
    for line in report.lines():
        logger.info("recover_archive%s: %s", " (dry-run)" if first else "", line)
    if first:
        await redis.set(RECOVERY_DRY_RUN_KEY, now.isoformat())
        if report.candidates:
            await alerts.notify_info(
                "Arşiv kurtarma — ilk tur (dry-run)",
                "\n".join(report.lines() + [
                    "Gerçek kurtarma bir sonraki turda (her saat :50) başlar; durdurmak için "
                    "ARCHIVE_RECOVERY_ENABLED=false.",
                ]),
            )
    if report.stopped is not None:
        await _force_b2_probe()
    if report.failed and not report.recovered and report.stopped != QUOTA:
        return False
    return report.as_dict()


async def write_daily_manifest(ctx: dict) -> None:
    """Dünün 24 saatlik özet manifest dosyasını oluşturur ve B2'ye yükler."""
    import tempfile
    from pathlib import Path

    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.scripts.archive.manifest import build_daily_manifest, write_manifest_json
    from src.scripts.archive.uploader import upload_file
    from src.scripts.archive import config as arc_cfg

    settings = get_settings()
    if not settings.archive.enabled:
        return

    yesterday = (datetime.now(tz=timezone.utc) - timedelta(days=1)).date()

    async with AsyncSessionLocal() as session:
        manifest_data = await build_daily_manifest(session, TABLE, yesterday)

    date_str = yesterday.isoformat()
    with tempfile.TemporaryDirectory() as tmp:
        local_path = Path(tmp) / f"{date_str}.json"
        write_manifest_json(manifest_data, local_path)

        b2_dir = arc_cfg.b2_daily_manifest_path(settings.archive, date_str).rsplit("/", 1)[0]
        await upload_file(local_path, b2_dir, settings.archive)

    status = manifest_data["status"]
    logger.info("write_daily_manifest: %s — %s", date_str, status)
    if status == "partial":
        logger.error(
            "write_daily_manifest: EKSIK SAATLER var (%s): %s",
            date_str,
            manifest_data.get("hours_missing"),
        )


async def backup_schema_metadata(ctx: dict) -> dict | bool | None:
    """Haftalık tablo yedeği: şema + traffic_locations, tunnel_segments, model_registry, calendar_overrides,
    weather_data, traffic_measurements (yalnız tkm_segment) → {b2_remote}/backups/YYYY-MM-DD/ (parquet +
    .sha256 + manifest.json; boyut + B2 SHA-1 ile doğrulanır). Bir adım başarısızsa False (diğerleri denenir)."""
    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.scripts.archive.metadata_backup import run_backup

    settings = get_settings()
    if not settings.archive.enabled:
        return None
    report = await run_backup(AsyncSessionLocal, settings, _utcnow().date())
    if report.errors:
        logger.error("backup_schema_metadata: %s", "; ".join(report.errors))
        return False
    logger.info("backup_schema_metadata: %s", report.as_dict())
    return report.as_dict()


async def restore_drill(ctx: dict) -> dict | bool | None:
    """Pazar (ya da önceki tur atlandıysa) bir arşiv saatini indirme remote'undan indirip doğrular.

    Uyuşmazlık → tek critical; indirme yolu kapalıysa atlanır, 3 gün üst üste atlanırsa warning.
    """
    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.scripts.archive import restore_drill as drill
    from src.services.b2_download_breaker import DownloadBreaker

    settings = get_settings()
    if not settings.archive.enabled:
        return None
    redis, alerts = await _alerts(settings)
    now = _utcnow()
    raw = await redis.get(drill.SKIPS_KEY)
    if not drill.is_due(now, int(raw) if raw and str(raw).isdigit() else 0):
        return None
    try:
        result = await drill.run_drill(
            AsyncSessionLocal, settings.archive, now,
            breaker=DownloadBreaker(redis, now, _event_sender(alerts)),
            tmp_root=settings.segment_forecast.tmp_dir,
        )
    except Exception:
        logger.exception("restore_drill başarısız")
        return False
    await drill.record_outcome(redis, result, now, alerts)
    log = logger.error if result.outcome == drill.MISMATCH else logger.info
    log("restore_drill: %s", result.line())
    return result.as_dict()
