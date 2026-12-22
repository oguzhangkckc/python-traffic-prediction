"""İzleme job'ları.

monitor_system  — her 5 dk: veri tazeliği, TKM format/donma, job heartbeat, arşiv, B2 erişimi (6 saatte bir;
                  yetki/kota/ağ sınıfına göre) + indirme remote'u, geri yükleme tatbikatı tazeliği, disk + dolma
                  tahmini, worker belleği (cgroup), tahmin tazeliği, lokasyon ölçüm yaşı (degraded tahmin), takvim
                  paketi, sır son kullanma tarihleri, admin kimlik bilgileri → alarm + health durumu
                  + dış ölü adam anahtarı (HEALTHCHECK_PING_URL) ping'i
daily_summary   — her gün 06:00 UTC (09:00 İstanbul): tek mesajlık günlük özet

Her kontrol bağımsızdır; biri hata verirse `check_error:<ad>` uyarısı üretilir, diğerleri çalışır.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import text

from src.infrastructure.notify.base import Level, istanbul_time
from src.services.monitor_checks import (
    DISK_FORECAST_DAYS,
    ArchiveStats,
    CheckResult,
    check_admin_credentials,
    check_archive,
    check_b2_access,
    check_calendar_package,
    check_chunk_backlog,
    check_data_freshness,
    check_disk,
    check_disk_forecast,
    check_last_deploy,
    check_download_remote,
    check_job_heartbeat,
    check_predictions,
    check_predictions_degraded,
    check_redis_evictions,
    check_redis_memory,
    check_restore_drill,
    check_secret_expiry,
    check_segment_model,
    check_segment_trainer,
    check_tkm_frozen,
    check_tkm_schema,
    check_worker_memory,
)

logger = logging.getLogger(__name__)

STATUS_KEY = "monitor:status"
STATUS_TTL_SECONDS = 3600
# Üretilip hiçbir kanala ulaştırılamayan alarm bu süreden eskiyse dış ping /fail'e gider.
UNDELIVERED_AFTER = timedelta(minutes=30)
PING_BODY_MAX_BYTES = 1024
ARCHIVE_TABLE = "segment_traffic"

HOUR = timedelta(hours=1)
B2_ACCESS_KEY = "monitor:b2_access"
B2_ACCESS_INTERVAL = timedelta(hours=6)
B2_ACCESS_TIMEOUT_SECONDS = 30
# TTL'siz: volatile-lru TTL'siz anahtarı atmaz. TTL'li olsaydı tahliye tam bu anahtarı silip artışı gizleyebilirdi.
EVICTED_KEY = "monitor:redis_evicted_keys"
# deploy/deploy.sh yazar (90 gün TTL): tag, sha, status (ok | rolled_back | rollback_failed | failed), rollback, reason, at
DEPLOY_LAST_KEY = "deploy:last"

ISTANBUL = ZoneInfo("Europe/Istanbul")
CGROUP_ROOT = Path("/sys/fs/cgroup")
# Günlük örnekler yerel gün başına bir anahtar, TTL'li (volatile-lru atabilir; kaybı yalnız eğilimi kısaltır)
WORKER_MEM_PEAK_KEY = "monitor:worker_mem_peak:{day}"
WORKER_MEM_PEAK_DAYS = 7
DISK_DAILY_KEY = "monitor:disk_daily:{day}"

# o.h: segment_traffic'teki en eski verinin saati. Ondan eski bitmemiş saatlerin DB'de verisi yok
# (kurtarma bekler); failed/retry yalnız verisi duran saatlerden sayılır; lost hiçbir sayıya girmez.
_ARCHIVE_STATS_SQL = text("""
    WITH oldest AS (
        SELECT date_trunc('hour', min(collected_at)) AS h FROM segment_traffic WHERE collected_at < :before
    )
    SELECT
        count(a.*) FILTER (WHERE a.status = 'failed' AND a.hour_bucket >= o.h),
        coalesce(max(a.retry_count) FILTER (
            WHERE a.status IN ('pending', 'exported', 'uploaded', 'failed') AND a.hour_bucket >= o.h), 0),
        count(a.*) FILTER (
            WHERE a.status IN ('pending', 'exported', 'uploaded', 'failed') AND (o.h IS NULL OR a.hour_bucket < o.h)),
        count(a.*) FILTER (WHERE a.status = 'lost'),
        o.h
    FROM oldest o
    LEFT JOIN archive_state a ON a.table_name = :table
    GROUP BY o.h
""")

# DB'de verisi olan ve arşivlenmemiş en eski saat; ORDER BY + LIMIT ile ilk eşleşmede durur.
_OLDEST_UNARCHIVED_SQL = text("""
    SELECT g.h
    FROM generate_series(CAST(:lo AS timestamptz), CAST(:hi AS timestamptz), interval '1 hour') AS g(h)
    LEFT JOIN archive_state a ON a.table_name = :table AND a.hour_bucket = g.h
    WHERE (a.status IS NULL OR a.status NOT IN ('verified', 'cleaned', 'lost'))
      AND EXISTS (
          SELECT 1 FROM segment_traffic s
          WHERE s.collected_at >= g.h AND s.collected_at < g.h + interval '1 hour'
      )
    ORDER BY g.h
    LIMIT 1
""")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _scalar(sql: str, **params: Any) -> Any:
    from src.infrastructure.database.connection import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        return await session.scalar(text(sql), params)


async def latest_collected_at() -> datetime | None:
    return await _scalar(
        "SELECT max(collected_at) FROM segment_traffic WHERE collected_at > now() - interval '1 day'"
    )


async def latest_prediction_at() -> datetime | None:
    return await _scalar("SELECT max(created_at) FROM predictions")


_LOCATION_DATA_SQL = text("""
    SELECT l.code,
           coalesce(cardinality(l.segment_ids), 0) > 0 AS mapped,
           max(m.time)                                 AS latest
    FROM traffic_locations l
    LEFT JOIN traffic_measurements m ON m.location_id = l.id AND m.time >= :since
    WHERE l.is_active
    GROUP BY l.code, mapped
    ORDER BY l.code
""")
LOCATION_DATA_WINDOW = timedelta(days=8)


async def location_data_latest(now: datetime) -> list[tuple[str, bool, datetime | None]]:
    """Aktif lokasyonlar: (kod, segment eşlemesi var mı, son ölçüm zamanı)."""
    from src.infrastructure.database.connection import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        rows = (await session.execute(_LOCATION_DATA_SQL, {"since": now - LOCATION_DATA_WINDOW})).all()
    return [(r.code, bool(r.mapped), r.latest) for r in rows]


async def database_size_bytes() -> int | None:
    return await _scalar("SELECT pg_database_size(current_database())")


_CHUNK_STATS_SQL = text("""
    SELECT count(*) AS n, min(range_start) AS oldest
    FROM timescaledb_information.chunks
    WHERE hypertable_name = :table
""")


async def chunk_stats() -> tuple[int, datetime | None]:
    """segment_traffic hypertable'ının chunk sayısı ve en eski chunk başlangıcı."""
    from src.infrastructure.database.connection import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        row = (await session.execute(_CHUNK_STATS_SQL, {"table": ARCHIVE_TABLE})).one()
    return int(row.n), row.oldest


async def archive_stats(now: datetime) -> ArchiveStats:
    from src.infrastructure.database.connection import AsyncSessionLocal

    current_hour = now.replace(minute=0, second=0, microsecond=0)
    async with AsyncSessionLocal() as session:
        row = (await session.execute(
            _ARCHIVE_STATS_SQL, {"table": ARCHIVE_TABLE, "before": current_hour}
        )).one()
        oldest_data = row[4]
        oldest_unarchived = None
        if oldest_data is not None and oldest_data < current_hour:
            oldest_unarchived = await session.scalar(
                _OLDEST_UNARCHIVED_SQL,
                {"table": ARCHIVE_TABLE, "lo": oldest_data, "hi": current_hour - HOUR},
            )
    return ArchiveStats(int(row[0]), int(row[1]), oldest_unarchived, int(row[2]), int(row[3]))


async def latest_archived_hour() -> datetime | None:
    return await _scalar(
        "SELECT max(hour_bucket) FROM archive_state WHERE table_name = :t AND status IN ('verified', 'cleaned')",
        t=ARCHIVE_TABLE,
    )


async def probe_b2_access(
    archive_settings: Any, latest_hour: datetime | None, now: datetime, previous: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Yükleme remote'unda kök listeleme + indirme remote'undan en son saatlik manifest.json.

    Hatalar sınıflanır (upload_kind / download_kind); kota sürüyorsa ilk görüldüğü an (quota_since)
    önceki sonuçtan taşınır.
    """
    import asyncio

    from src.infrastructure.rclone import (
        QUOTA,
        cat_file,
        classify_exception,
        classify_failure,
        download_remote,
        list_top_dirs,
        remote_type,
    )
    from src.scripts.archive.config import remote_dir_for

    probe: dict[str, Any] = {
        "checked_at": now.isoformat(),
        "upload_remote": archive_settings.b2_remote,
        "download_remote": download_remote(archive_settings),
        "upload_error": None,
        "download_error": None,
    }
    try:
        await asyncio.to_thread(
            list_top_dirs, archive_settings, archive_settings.b2_remote, timeout=B2_ACCESS_TIMEOUT_SECONDS
        )
    except Exception as exc:
        probe["upload_error"] = str(exc)[:300]
        probe["upload_kind"] = classify_exception(exc, listing_ok=False)
    if latest_hour is not None:
        hour_dir = remote_dir_for(probe["download_remote"], ARCHIVE_TABLE, latest_hour)
        probe["download_path"] = f"{hour_dir}/manifest.json"
        try:
            await asyncio.to_thread(
                cat_file, archive_settings, probe["download_path"], timeout=B2_ACCESS_TIMEOUT_SECONDS
            )
        except Exception as exc:
            probe["download_error"] = str(exc)[:300]
            probe["download_kind"] = await asyncio.to_thread(classify_failure, archive_settings, exc, hour_dir)
    else:
        probe["download_skipped"] = "arşivlenmiş saat yok"
    probe["download_remote_type"] = await asyncio.to_thread(remote_type, archive_settings, probe["download_remote"])
    if QUOTA in (probe.get("upload_kind"), probe.get("download_kind")):
        probe["quota_since"] = (previous or {}).get("quota_since") or now.isoformat()
    return probe


def disk_used_pct(path: str) -> float | None:
    if not Path(path).exists():
        return None
    usage = shutil.disk_usage(path)
    return 100.0 * usage.used / usage.total


def _read_int(path: Path) -> int | None:
    try:
        raw = path.read_text().strip()
    except OSError:
        return None
    return int(raw) if raw.isdigit() else None


def _stat_value(path: Path, field: str) -> int:
    try:
        for line in path.read_text().splitlines():
            name, _, value = line.partition(" ")
            if name == field:
                return int(value)
    except (OSError, ValueError):
        pass
    return 0


def cgroup_memory(root: Path = CGROUP_ROOT) -> tuple[int | None, int | None]:
    """Bu konteynerin (monitor worker'da çalışır) bellek kullanımı ve sınırı, bayt. Kullanım docker stats gibi
    inactive_file hariç: memory.current page cache'i de sayar, parquet yazan worker'da sınırı yalancı doldurur.
    cgroup v2, yoksa v1; sınır yoksa (max / dev makinesi) limit None."""
    if (root / "memory.current").exists():
        current, limit = _read_int(root / "memory.current"), _read_int(root / "memory.max")
        inactive = _stat_value(root / "memory.stat", "inactive_file")
    else:
        v1 = root / "memory"
        current, limit = _read_int(v1 / "memory.usage_in_bytes"), _read_int(v1 / "memory.limit_in_bytes")
        inactive = _stat_value(v1 / "memory.stat", "total_inactive_file")
        if limit is not None and limit >= 2**60:
            limit = None
    if current is None:
        return None, limit
    return max(current - inactive, 0), limit


def _local_days(now: datetime, n: int) -> list[str]:
    today = now.astimezone(ISTANBUL).date()
    return [(today - timedelta(days=i)).isoformat() for i in range(n)]


async def record_worker_memory_peak(redis: Any, used: int, limit: int | None, now: datetime) -> dict[str, int]:
    """Bugünün (yerel gün) tepe değerini günceller; son WORKER_MEM_PEAK_DAYS günün tepeleri (MB) döner."""
    days = _local_days(now, WORKER_MEM_PEAK_DAYS)
    key = WORKER_MEM_PEAK_KEY.format(day=days[0])
    raw = await redis.get(key)
    if raw is None or used > json.loads(raw)["peak_bytes"]:
        payload = {"peak_bytes": used, "limit_bytes": limit, "at": now.isoformat()}
        await redis.set(key, json.dumps(payload), ex=(WORKER_MEM_PEAK_DAYS + 1) * 86400)
    values = await redis.mget(*(WORKER_MEM_PEAK_KEY.format(day=d) for d in days))
    return {d: round(json.loads(v)["peak_bytes"] / 2**20) for d, v in zip(days, values, strict=True) if v}


async def record_disk_sample(redis: Any, pct: float, db_size: int | None, now: datetime,
                             days: int) -> list[tuple[date, float, int | None]]:
    """Bugünün disk örneğini yazar (gün içinde son ölçüm kalır); son `days` günün örnekleri döner."""
    day_keys = _local_days(now, days)
    payload = {"disk_used_pct": round(pct, 2), "db_size_bytes": db_size, "at": now.isoformat()}
    await redis.set(DISK_DAILY_KEY.format(day=day_keys[0]), json.dumps(payload), ex=(days + 1) * 86400)
    values = await redis.mget(*(DISK_DAILY_KEY.format(day=d) for d in day_keys))
    samples = []
    for d, v in zip(day_keys, values, strict=True):
        if v:
            data = json.loads(v)
            samples.append((date.fromisoformat(d), float(data["disk_used_pct"]), data.get("db_size_bytes")))
    return sorted(samples)


def secret_env() -> dict[str, str]:
    """os.environ + .env (container'da .env zaten ortamda; yerelde yalnızca dosyada)."""
    from dotenv import dotenv_values

    merged = {k: v for k, v in dotenv_values(".env").items() if v is not None}
    merged.update(os.environ)
    return merged


def build_alert_manager(redis: Any, settings: Any) -> Any:
    from src.infrastructure.notify import AlertManager, build_notifier

    return AlertManager(
        redis,
        build_notifier(settings.notify),
        warning_repeat=timedelta(hours=settings.notify.warning_repeat_hours),
        critical_repeat=timedelta(hours=settings.notify.critical_repeat_hours),
    )


_alert_manager = build_alert_manager


def undelivered_alerts(open_alerts: dict[str, dict], now: datetime) -> list[str]:
    """Hiç iletilemeyen (last_sent=None) ve UNDELIVERED_AFTER'dan eski alarmlar."""
    keys = []
    for key, state in open_alerts.items():
        first_seen = _parse_dt(state.get("first_seen"))
        if state.get("last_sent") is None and first_seen and now - first_seen > UNDELIVERED_AFTER:
            keys.append(key)
    return sorted(keys)


def _clip_bytes(text: str, limit: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[: limit - 3].decode("utf-8", errors="ignore") + "…"


def healthcheck_failure_reason(open_alerts: dict[str, dict], undelivered: list[str]) -> str | None:
    """/fail gövdesi (healthchecks.io e-postasında görünür); sorun yoksa None."""
    critical = sorted(
        state.get("title", key) for key, state in open_alerts.items()
        if state.get("level") == Level.CRITICAL.value
    )
    parts = []
    if critical:
        parts.append("Açık critical alarm: " + "; ".join(critical))
    if undelivered:
        parts.append(f"{len(undelivered)} alarm iletilemedi: " + ", ".join(undelivered))
    return _clip_bytes("\n".join(parts), PING_BODY_MAX_BYTES) if parts else None


async def _ping_healthcheck(url: str, failure_reason: str | None) -> None:
    base = url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            if failure_reason is None:
                resp = await client.get(base)
            else:
                resp = await client.post(base + "/fail", content=failure_reason.encode("utf-8"))
        if resp.status_code >= 400:
            logger.warning("healthcheck ping HTTP %d", resp.status_code)
    except httpx.HTTPError as exc:
        logger.warning("healthcheck ping başarısız: %s", type(exc).__name__)


def _registry_silences() -> dict[str, timedelta]:
    from src.services.job_manager import JOB_REGISTRY

    return {name: job.max_silence for name, job in JOB_REGISTRY.items()}


async def run_checks(
    redis: Any,
    settings: Any,
    now: datetime,
    job_silences: dict[str, timedelta] | None = None,
) -> tuple[list[CheckResult], dict]:
    """Tüm kontrolleri çalıştırır. (sonuçlar, health durumu) döner."""
    from src.services.job_heartbeat import read_heartbeats, read_worker_started
    from src.services.tkm_metrics import read_snapshot

    results: list[CheckResult] = []
    status: dict[str, Any] = {"checked_at": now.isoformat()}

    async def guarded(name: str, fn: Callable[[], Awaitable[None]]) -> None:
        key, title = f"check_error:{name}", f"İzleme kontrolü çalışmadı: {name}"
        try:
            await fn()
        except Exception as exc:
            logger.exception("monitor_system: %s kontrolü hata verdi", name)
            results.append(CheckResult(key, Level.WARNING, title, f"{type(exc).__name__}: {exc}"[:300]))
        else:
            results.append(CheckResult(key, None, title))

    data_fresh = False

    async def freshness() -> None:
        nonlocal data_fresh
        try:
            latest = await latest_collected_at()
        except Exception as exc:
            # DB'ye ulaşılamıyorsa veri tazeliği doğrulanamaz; ayrıca check_error üretmeye gerek yok.
            logger.exception("monitor_system: segment_traffic sorgusu başarısız")
            results.append(CheckResult(
                "data_stale", Level.CRITICAL, "Canlı veri toplanmıyor",
                f"Veritabanı sorgusu başarısız: {type(exc).__name__}",
            ))
            return
        result = check_data_freshness(latest, now)
        data_fresh = result.level is None
        status["data_latest_at"] = latest.isoformat() if latest else None
        results.append(result)

    async def tkm() -> None:
        snapshot = await read_snapshot(redis, now)
        results.append(check_tkm_schema(snapshot))
        results.append(check_tkm_frozen(snapshot.data_date_changed_at, now, data_fresh))
        status["tkm_last_count"] = snapshot.last_count

    async def heartbeats() -> None:
        silences = job_silences if job_silences is not None else _registry_silences()
        beats = await read_heartbeats(redis, list(silences))
        started = await read_worker_started(redis)
        jobs = {}
        for name, max_silence in silences.items():
            beat = beats[name]
            results.append(check_job_heartbeat(
                name, max_silence, beat.last_ok, beat.last_err, started, now, beat.failing_since
            ))
            jobs[name] = beat.last_ok.isoformat() if beat.last_ok else None
        status["jobs"] = jobs

    async def archive() -> None:
        if not settings.archive.enabled:
            return
        stats = await archive_stats(now)
        results.extend(check_archive(stats, now))
        backlog = stats.backlog(now)
        status["archive_backlog_hours"] = round(backlog.total_seconds() / 3600, 2) if backlog else 0.0
        status["archive_recovery_pending"] = stats.recovery_pending
        status["archive_lost_hours"] = stats.lost_count

    async def chunks() -> None:
        if not settings.archive.enabled:
            return
        count, oldest = await chunk_stats()
        results.append(check_chunk_backlog(oldest, count, settings.archive.retention_hours, now))
        status["segment_traffic_chunks"] = count
        status["segment_traffic_oldest_chunk"] = oldest.isoformat() if oldest else None

    async def b2_access() -> None:
        from src.services.b2_download_breaker import DownloadBreaker

        if not settings.archive.enabled:
            return
        raw = await redis.get(B2_ACCESS_KEY)
        probe = json.loads(raw) if raw else None
        checked_at = _parse_dt(probe.get("checked_at")) if probe else None
        if checked_at is None or now - checked_at >= B2_ACCESS_INTERVAL:
            probe = await probe_b2_access(settings.archive, await latest_archived_hour(), now, previous=probe)
            await redis.set(B2_ACCESS_KEY, json.dumps(probe), ex=int(2 * B2_ACCESS_INTERVAL.total_seconds()))
        results.append(check_b2_access(probe, now))
        results.append(check_download_remote(
            settings.archive.download_remote, probe.get("download_remote", ""), probe.get("download_remote_type")
        ))
        breaker = DownloadBreaker(redis, now)
        open_until = await breaker.open_until()
        status["b2_access"] = {
            "checked_at": probe.get("checked_at"),
            "upload_ok": not probe.get("upload_error"),
            "download_ok": None if probe.get("download_skipped") else not probe.get("download_error"),
            "upload_kind": probe.get("upload_kind"),
            "download_kind": probe.get("download_kind"),
            "download_remote_type": probe.get("download_remote_type"),
            "download_closed_until": open_until.isoformat() if open_until else None,
            "download_closed_reason": await breaker.open_reason(),
        }

    async def restore_drill() -> None:
        from src.scripts.archive.restore_drill import LAST_OK_KEY, WATCH_SINCE_KEY

        if not settings.archive.enabled:
            return
        await redis.set(WATCH_SINCE_KEY, now.isoformat(), nx=True)
        last_ok = _parse_dt(await redis.get(LAST_OK_KEY))
        results.append(check_restore_drill(last_ok, _parse_dt(await redis.get(WATCH_SINCE_KEY)), now))
        status["restore_drill_last_ok"] = last_ok.isoformat() if last_ok else None

    async def disk() -> None:
        try:
            db_size = await database_size_bytes()
        except Exception as exc:
            logger.warning("monitor_system: pg_database_size okunamadı: %s", type(exc).__name__)
            db_size = None
        status["db_size_bytes"] = db_size
        pct = disk_used_pct(settings.monitor.disk_path)
        status["disk_used_pct"] = round(pct, 1) if pct is not None else None
        if pct is None:
            logger.debug("monitor_system: %s yok, disk kontrolü atlandı", settings.monitor.disk_path)
            return
        results.append(check_disk(pct, settings.monitor.disk_path, db_size))
        samples = await record_disk_sample(redis, pct, db_size, now, DISK_FORECAST_DAYS)
        results.append(check_disk_forecast(samples, settings.monitor.disk_path))
        status["disk_daily"] = [
            {"day": d.isoformat(), "disk_used_pct": p, "db_size_bytes": b} for d, p, b in samples
        ]

    async def worker_memory() -> None:
        used, limit = cgroup_memory()
        if used is None:
            status["worker_memory"] = None
            return
        results.append(check_worker_memory(used, limit))
        status["worker_memory"] = {
            "used_bytes": used, "limit_bytes": limit,
            "pct": round(100 * used / limit, 1) if limit else None,
            "peaks_mb": await record_worker_memory_peak(redis, used, limit, now),
        }

    async def admin_creds() -> None:
        from src.services import admin_credentials

        report = await admin_credentials.read_report(redis)
        if report is not None:
            problems, source = list(report.get("problems") or []), "api"
        else:
            problems, source = admin_credentials.settings_problems(settings), "worker"
        results.append(check_admin_credentials(problems, source))
        status["admin_credentials"] = {"ok": not problems, "source": source, "problems": problems}

    async def predictions() -> None:
        results.append(check_predictions(await latest_prediction_at(), now))

    async def segment_model() -> None:
        from src.services.segment_forecast_worker import active_version

        seg = settings.segment_forecast
        version = active_version(seg.artifacts_dir)
        results.append(check_segment_model(seg.enabled, version, seg.artifacts_dir))
        status["segfc_version"] = version

    async def segment_trainer() -> None:
        from src.segment_forecast.trainer import last_ok_reference, read_state
        from src.services.segment_forecast_worker import active_version

        seg = settings.segment_forecast
        if not seg.enabled:
            return
        state = await read_state(redis, Path(seg.artifacts_dir))
        version = active_version(seg.artifacts_dir)
        meta = None
        if version:
            meta = json.loads((Path(seg.artifacts_dir) / version / "meta.json").read_text(encoding="utf-8"))
        reference, source = last_ok_reference(state, meta)
        results.append(check_segment_trainer(
            seg.enabled, reference, source, now, timedelta(days=seg.trainer_stale_days),
            (state or {}).get("status"), (state or {}).get("reason"),
        ))
        status["segfc_trainer"] = {
            "last_run_at": (state or {}).get("run_at"),
            "status": (state or {}).get("status"),
            "decision": ((state or {}).get("evaluation") or {}).get("decision"),
            "last_ok_at": (state or {}).get("last_ok_at"),
        }

    async def redis_memory() -> None:
        info = await redis.info("memory")
        used, maxmemory = info.get("used_memory"), info.get("maxmemory")
        results.append(check_redis_memory(used, maxmemory, info.get("maxmemory_policy")))
        status["redis_used_pct"] = round(100 * used / maxmemory, 1) if used and maxmemory else None

    async def redis_evictions() -> None:
        evicted = (await redis.info("stats")).get("evicted_keys")
        previous = await redis.get(EVICTED_KEY)
        results.append(check_redis_evictions(evicted, int(previous) if previous is not None else None))
        if evicted is not None:
            await redis.set(EVICTED_KEY, evicted)
        status["redis_evicted_keys"] = evicted

    async def location_data() -> None:
        # Eşlemesiz lokasyonların canlı kaynağı yok (Faz 3b'ye kadar tasarım gereği degraded);
        # alarm yalnız eşlemelilerde, eşlemesizler health durumunda listelenir.
        rows = await location_data_latest(now)
        ages = {code: (now - latest) if latest else None for code, mapped, latest in rows if mapped}
        max_age = timedelta(hours=settings.prediction.max_data_age_hours)
        results.append(check_predictions_degraded(ages, max_age))
        status["location_data_age_hours"] = {
            code: round(age.total_seconds() / 3600, 2) if age is not None else None
            for code, age in ages.items()
        }
        status["unmapped_locations"] = [code for code, mapped, _ in rows if not mapped]

    async def last_deploy() -> None:
        raw = await redis.get(DEPLOY_LAST_KEY)
        record = json.loads(raw) if raw else None
        results.append(check_last_deploy(record))
        status["deploy"] = record

    async def secrets() -> None:
        results.extend(check_secret_expiry(secret_env(), now.date()))

    async def calendar() -> None:
        from src.data.preprocessors import holiday_calendar as hc

        year = now.astimezone(hc.LOCAL_TZ).year + 1
        results.append(check_calendar_package(
            year, hc.package_available(), hc.religious_holidays(year),
            (hc.RAMAZAN_BAYRAMI, hc.KURBAN_BAYRAMI),
        ))

    await guarded("data", freshness)
    await guarded("tkm", tkm)
    await guarded("jobs", heartbeats)
    await guarded("archive", archive)
    await guarded("chunks", chunks)
    await guarded("b2_access", b2_access)
    await guarded("restore_drill", restore_drill)
    await guarded("disk", disk)
    await guarded("worker_memory", worker_memory)
    await guarded("predictions", predictions)
    await guarded("segment_model", segment_model)
    await guarded("segment_trainer", segment_trainer)
    await guarded("redis_memory", redis_memory)
    await guarded("redis_evictions", redis_evictions)
    await guarded("location_data", location_data)
    await guarded("secrets", secrets)
    await guarded("calendar", calendar)
    await guarded("admin_credentials", admin_creds)
    await guarded("deploy", last_deploy)
    return results, status


async def run_monitor(
    redis: Any,
    settings: Any,
    alerts: Any,
    now: datetime,
    job_silences: dict[str, timedelta] | None = None,
) -> bool:
    results, status = await run_checks(redis, settings, now, job_silences)
    for result in results:
        try:
            if result.level is None:
                await alerts.resolve(result.key)
            else:
                await alerts.fire(result.key, result.level, result.title, result.detail)
        except Exception:
            logger.exception("monitor_system: %s alarmı işlenemedi", result.key)

    open_alerts = await alerts.open_alerts()
    status["open_alerts"] = len(open_alerts)
    status["open_alert_keys"] = sorted(open_alerts)
    await redis.set(STATUS_KEY, json.dumps(status), ex=STATUS_TTL_SECONDS)

    undelivered = undelivered_alerts(open_alerts, now)
    if undelivered:
        logger.error(
            "monitor_system: %d alarm hiçbir kanala iletilemedi: %s", len(undelivered), undelivered
        )
    if settings.monitor.healthcheck_ping_url:
        await _ping_healthcheck(
            settings.monitor.healthcheck_ping_url,
            healthcheck_failure_reason(open_alerts, undelivered),
        )

    errors = [r.key for r in results if r.key.startswith("check_error:") and r.level]
    logger.info(
        "monitor_system: %d kontrol, %d açık alarm%s",
        len(results), len(open_alerts), f", çalışmayan: {errors}" if errors else "",
    )
    return not errors


async def monitor_system(ctx: dict) -> bool | None:
    from config.settings import get_settings
    from src.infrastructure.cache.redis_manager import get_redis

    settings = get_settings()
    if not settings.monitor.enabled:
        return None
    redis = await get_redis()
    return await run_monitor(redis, settings, _alert_manager(redis, settings), _utcnow())


def _parse_dt(raw: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(raw) if raw else None
    except (TypeError, ValueError):
        return None


async def read_health_status(redis: Any, now: datetime) -> dict[str, Any]:
    """/health için yalnızca Redis okur: monitor_system'in son durumu + son başarılı toplama."""
    from src.services.tkm_metrics import LAST_COLLECTED_KEY

    raw_status, raw_collected = await redis.mget(STATUS_KEY, LAST_COLLECTED_KEY)
    status = json.loads(raw_status) if raw_status else {}
    candidates = [
        t for t in (_parse_dt(raw_collected), _parse_dt(status.get("data_latest_at"))) if t is not None
    ]
    latest = max(candidates) if candidates else None
    return {
        "monitor_checked_at": status.get("checked_at"),
        "data_age_seconds": round((now - latest).total_seconds(), 1) if latest else None,
        "archive_backlog_hours": status.get("archive_backlog_hours"),
        "open_alerts": status.get("open_alerts"),
        "jobs": status.get("jobs") or {},
    }


def _swap_line(pair: dict[str, Any]) -> str:
    f, b = pair["pair"]
    parts = []
    if pair.get("mae_direct"):
        d, s = pair["mae_direct"], pair["mae_swapped"]
        parts.append(f"canlı 24 sa MAE g/d {d[0]:.1f}/{d[1]:.1f}, takaslı {s[0]:.1f}/{s[1]:.1f} (n {pair['n']})")
    profile = pair.get("profile")
    if profile:
        parts.append(f"dedektör profili Δr {profile['dr']:+.2f} → {profile['decision']}")
    basis = pair.get("basis", "tahmin")
    return f"  • {f}/{b}: " + (" · ".join(parts) or "veri yok") + f" [karar: {basis}]"


async def forecast_summary(redis: Any, now: datetime) -> list[str]:
    """Dünkü tahmin MAE'leri (location_forecast_metrics) + son Kartal/Kumkapı yön takası kontrolü."""
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.services.forecast_metrics import summary_lines, yesterday
    from src.services.location_worker import SWAP_LAST_KEY

    lines: list[str] = []
    try:
        async with AsyncSessionLocal() as session:
            lines += await summary_lines(session, yesterday(now))
    except Exception as exc:
        logger.warning("Günlük özet: tahmin metrikleri okunamadı: %s", exc)
        lines.append(f"Tahmin hatası: okunamadı ({type(exc).__name__})")
    raw = await redis.get(SWAP_LAST_KEY)
    if raw:
        data = json.loads(raw)
        lines.append(f"Yön takası kontrolü ({istanbul_time(datetime.fromisoformat(data['checked_at']))}):")
        lines.extend(_swap_line(p) for p in data.get("pairs", []))
    return lines


async def build_daily_summary(
    redis: Any, settings: Any, now: datetime, open_alerts: dict[str, dict]
) -> str:
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.services.tkm_metrics import read_snapshot

    lines = []
    snapshot = await read_snapshot(redis, now)
    expected = 1440 // settings.tkm.segment_collect_interval_minutes
    got = len(snapshot.counts_24h)
    lines.append(f"Toplanan snapshot (24 sa): {got}/{expected} (kapsama %{100 * got / expected:.1f})")

    if settings.archive.enabled:
        window_end = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
        window_start = window_end - timedelta(hours=24)
        async with AsyncSessionLocal() as session:
            archived = await session.scalar(
                text(
                    "SELECT count(*) FROM archive_state WHERE table_name = :t "
                    "AND status IN ('verified', 'cleaned') "
                    "AND hour_bucket >= :start AND hour_bucket < :end"
                ),
                {"t": ARCHIVE_TABLE, "start": window_start, "end": window_end},
            )
        lines.append(f"Arşivlenen saat: {archived}/24 (eksik: {24 - int(archived or 0)})")
    else:
        lines.append("Arşiv: kapalı (ARCHIVE_ENABLED=false)")

    pct = disk_used_pct(settings.monitor.disk_path)
    db_size = await database_size_bytes()
    disk = f"%{pct:.1f}" if pct is not None else "ölçülemedi"
    db = f"{db_size / 1024**3:.2f} GB" if db_size is not None else "?"
    lines.append(f"Disk: {disk} · veritabanı {db}")
    lines.extend(await forecast_summary(redis, now))

    lines.append(f"Açık alarm: {len(open_alerts)}")
    lines.extend(
        sorted(f"  • [{state['level']}] {state['title']}" for state in open_alerts.values())
    )
    return "\n".join(lines)


async def daily_summary(ctx: dict) -> bool | None:
    from config.settings import get_settings
    from src.infrastructure.cache.redis_manager import get_redis

    settings = get_settings()
    if not settings.monitor.enabled:
        return None
    redis = await get_redis()
    now = _utcnow()
    alerts = _alert_manager(redis, settings)
    body = await build_daily_summary(redis, settings, now, await alerts.open_alerts())
    sent = await alerts.notify_info(f"Günlük özet — {istanbul_time(now)[:10]}", body)
    logger.info("daily_summary: %s\n%s", "gönderildi" if sent else "GÖNDERİLEMEDİ", body)
    return sent
