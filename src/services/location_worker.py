"""
Lokasyon ölçümü job'ları: TKM segmentlerinden saatlik traffic_measurements (zamanlamalar job_manager.py'de).

  materialize_location_measurements  her saat :05  son 2 tam saat, 15 dk bin'lerden (upsert)
  backfill_location_measurements     her saat :25  son 8 günün eksik saatleri: 15m → bin deposu →
                                                   yerel arşiv kopyası → B2 indirme remote'u
                                                   (devre kesici açıksa B2 atlanır)
  location_startup_catchup           açılışta kuyruğa atılır (on_startup'ı bloklamaz):
                                     15 dk özet catch-up (≤24 sa) + son 48 saatin ölçümleri
  sync_location_segments             her gün 05:00  eşleme koruması (plan 3.3) + Kartal/Kumkapı yön takası
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.services.location_measurements import (
    backfill_missing,
    day_settled,
    floor_hour,
    local_hours_to_add,
    materialize_range,
)

logger = logging.getLogger(__name__)

MATERIALIZE_HOURS = 2
STARTUP_MATERIALIZE_HOURS = 48
BACKFILL_DAYS = 8
B2_DAYS_PER_RUN = 1
LOCAL_DAYS_PER_RUN = 2
LOCAL_TRIED_KEY = "backfill:local_tried:{day}"
B2_TRIED_TTL = timedelta(days=BACKFILL_DAYS + 2)
B2_RETRY_AFTER_ERROR = timedelta(hours=6)
# Kesiciyi açmayan işleme hatasında aynı gün günde birden çok indirilip B2 indirme kotasını yemesin
B2_RETRY_AFTER_INGEST_ERROR = timedelta(hours=24)
INGEST_ERROR_TITLE = "B2 günü işlenemedi (rclone dışı hata)"
DUCKDB_OOM_HINT = (
    "DuckDB bellek sınırı (SEGFC_DUCKDB_MEMORY_LIMIT) aşıldı; toplama saat saat yapılır, tekrarlıyorsa "
    "sınırı ve worker belleğini docs/ops.md \"Bellek bütçesi\"ne göre kontrol edin"
)
B2_TRIED_KEY = "backfill:b2_tried:{day}"
B2_IN_PROGRESS = "in_progress"
# Derin geçmişte (yeniden eğitim) indirmeden önce günün saat dosyaları listelenir; azsa gün indirilmez
DEEP_MIN_HOUR_FILES = 20
DEEP_LISTINGS_PER_RUN = 120
_HOUR_FILE = re.compile(r"^hour=(\d{2})/segment_traffic_[^/]+\.parquet$")
# ARQ'da kayıtlı adı (job_manager.UnifiedWorkerSettings.functions); test eşleşmeyi doğrular
STARTUP_CATCHUP_JOB = "location_startup_catchup"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _is_duckdb_oom(exc: BaseException) -> bool:
    """duckdb.OutOfMemoryException (sınıf adıyla: duckdb burada import edilmez), zincirin herhangi bir halkasında."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        if type(cur).__name__ == "OutOfMemoryException":
            return True
        seen.add(id(cur))
        cur = cur.__cause__ or cur.__context__
    return False


def _ingest_day(archive: Any, seg: Any, store: Any, day: date, base: Path) -> dict:
    from src.segment_forecast.ingest import ingest_from_b2

    # Temizlik thread'in içinde: iptal edilen coroutine klasörü thread kullanırken silmesin.
    try:
        return ingest_from_b2(archive, store, day, day, base, seg.bin_minutes, False, seg.duckdb_threads,
                              memory_limit=seg.duckdb_memory_limit, merge=True)
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _ingest_local_day(archive: Any, seg: Any, store: Any, day: date, spill: Path) -> dict:
    from src.segment_forecast.ingest import ingest_local

    try:
        return ingest_local(Path(archive.local_dir), store, day, day, seg.bin_minutes, False, seg.duckdb_threads,
                            memory_limit=seg.duckdb_memory_limit, spill_dir=spill, merge=True)
    finally:
        shutil.rmtree(spill, ignore_errors=True)


class LocalArchiveFetcher:
    """Bir günü yerel arşiv kopyalarından (ARCHIVE_LOCAL_DIR) bin deposuyla birleştirir; B2'den önce
    denenir, indirme gerektirmez. Yalnız eksik saatlerden biri yerelde olup depoda yoksa çalışır
    (yerel kopyalar Faz 4a'dan beri ve çoğu gün kısmi). Her gün en fazla bir kez (Redis işareti)."""

    def __init__(self, redis: Any, archive_settings: Any, seg_settings: Any, store: Any, now: datetime) -> None:
        self._redis = redis
        self._archive = archive_settings
        self._seg = seg_settings
        self._store = store
        self._now = now

    async def can_fetch(self, day: date, hours: set[int]) -> bool:
        if not day_settled(day, self._now):
            return False
        if await self._redis.exists(LOCAL_TRIED_KEY.format(day=day.isoformat())):
            return False
        return bool(hours & await asyncio.to_thread(local_hours_to_add, self._archive.local_dir, self._store, day))

    async def fetch(self, day: date) -> None:
        key = LOCAL_TRIED_KEY.format(day=day.isoformat())
        spill = Path(self._seg.tmp_dir) / "segfc_local"
        await self._redis.set(key, B2_IN_PROGRESS, ex=int(B2_RETRY_AFTER_ERROR.total_seconds()))
        try:
            stats = await asyncio.to_thread(_ingest_local_day, self._archive, self._seg, self._store, day, spill)
        except Exception as exc:
            logger.exception("backfill: %s yerel arşivden özetlenemedi", day)
            await self._redis.set(key, f"error:{type(exc).__name__}", ex=int(B2_RETRY_AFTER_ERROR.total_seconds()))
            return
        await self._redis.set(key, json.dumps(stats, default=str), ex=int(B2_TRIED_TTL.total_seconds()))
        logger.info("backfill: %s yerel arşivden depoyla birleştirildi (%d bin satırı, %d yeni, eksik saatler %s)",
                    day, stats.get("rows", 0), stats.get("rows_added", 0),
                    stats.get("missing_hours", {}).get(day.isoformat(), []))


class ArchiveB2Fetcher:
    """Bir günün ham arşivini indirme remote'undan indirip bin deposuna özetler. Önce günün saat dosyaları
    --fast-list ile listelenir (gün başına tek Class C): yalnız bekleyen saatlerden biri B2'de olup depoda
    yoksa indirilir; değilse (TKM boşluğu: saat kaynakta da yok) gün işaretlenir, indirme yok. Derin günde
    (old_day_ttl verilmiş, saatlik pencerenin dışında) B2'de < DEEP_MIN_HOUR_FILES saat varsa gün indirilmez,
    işaret old_day_ttl kadar kalır, missing_days'e yazılır. Her gün en fazla bir kez denenir (Redis işareti).
    Devre kesiciyi yalnız rclone hataları (listeleme / indirme) besler, açıkken B2 hiç denenmez; indirilmiş
    günü işleme hatası error log + warning (kesici açılmaz)."""

    def __init__(
        self, redis: Any, archive_settings: Any, seg_settings: Any, store: Any, now: datetime,
        breaker: Any = None, old_day_ttl: timedelta | None = None,
        notify: Callable[[str, str, str], Awaitable[Any]] | None = None,
    ) -> None:
        self._redis = redis
        self._archive = archive_settings
        self._seg = seg_settings
        self._store = store
        self._now = now
        self._breaker = breaker
        self._old_day_ttl = old_day_ttl
        self._notify = notify
        self._listings = 0
        self.missing_days: list[dict[str, Any]] = []

    def _is_deep(self, day: date) -> bool:
        return self._old_day_ttl is not None and day < self._now.date() - B2_TRIED_TTL

    def _tried_ttl(self, day: date) -> timedelta:
        # Saatlik job'un penceresi dışındaki gün (yeniden eğitimin derin geçmişi): B2'de olmayan gün her
        # turda bütçeyi yemesin; indirilen gün zaten bin deposunda kalır.
        if self._is_deep(day):
            return self._old_day_ttl
        return B2_TRIED_TTL

    async def _mark(self, key: str, day: date, info: dict[str, Any]) -> None:
        await self._redis.set(key, json.dumps(info), ex=int(self._tried_ttl(day).total_seconds()))

    async def _b2_hours(self, day: date, key: str) -> set[int] | None:
        """B2'deki saat dosyalarının UTC saatleri; listeleme hatasında None (gün bu turda indirilmez)."""
        from src.infrastructure.rclone import list_paths

        try:
            paths = await asyncio.to_thread(list_paths, self._archive, self._day_dir(day))
        except Exception as exc:
            logger.warning("backfill: %s B2 listelemesi başarısız, indirilmedi: %s", day, exc)
            await self._redis.set(key, f"error:listing:{type(exc).__name__}",
                                  ex=int(B2_RETRY_AFTER_ERROR.total_seconds()))
            await self._record_rclone_failure(day, exc, "listeleme")
            return None
        return {int(m.group(1)) for p in paths if (m := _HOUR_FILE.match(p))}

    async def can_fetch(self, day: date, hours: set[int]) -> bool:
        from src.infrastructure.rclone import download_remote

        if not self._archive.enabled or not download_remote(self._archive):
            return False
        if not day_settled(day, self._now):
            return False
        if self._breaker is not None and await self._breaker.is_open():
            return False
        key = B2_TRIED_KEY.format(day=day.isoformat())
        if await self._redis.exists(key):
            return False
        deep = self._is_deep(day)
        if deep:
            if self._listings >= DEEP_LISTINGS_PER_RUN:
                return False
            self._listings += 1
        b2_hours = await self._b2_hours(day, key)
        if b2_hours is None:
            return False
        if deep and len(b2_hours) < DEEP_MIN_HOUR_FILES:
            await self._mark(key, day, {"listed_hours": len(b2_hours), "skipped": "B2'de eksik gün"})
            self.missing_days.append({"day": day.isoformat(), "hours": len(b2_hours)})
            logger.warning("backfill: %s B2'de eksik gün (%d saat dosyası < %d), indirilmedi",
                           day, len(b2_hours), DEEP_MIN_HOUR_FILES)
            return False
        stored = await asyncio.to_thread(self._store.day_hours, day) if self._store is not None else set()
        if hours & (b2_hours - stored):
            return True
        await self._mark(key, day, {
            "listed_hours": len(b2_hours), "store_hours": len(stored), "pending_hours": sorted(hours),
            "skipped": "bekleyen saatler B2'de yok ya da depoda",
        })
        logger.info("backfill: %s indirilmedi: bekleyen saatler %s B2'de yok ya da depoda (B2 %d, depo %d saat)",
                    day, sorted(hours), len(b2_hours), len(stored))
        return False

    def _day_dir(self, day: date) -> str:
        from src.infrastructure.rclone import download_remote

        return (f"{download_remote(self._archive)}/segment_traffic/year={day.year}/month={day.month:02d}"
                f"/day={day.day:02d}")

    async def _record_rclone_failure(self, day: date, exc: BaseException, step: str) -> None:
        from src.infrastructure.rclone import RcloneError, classify_failure

        if self._breaker is None or not isinstance(exc, RcloneError):
            return
        kind = await asyncio.to_thread(classify_failure, self._archive, exc, self._day_dir(day))
        await self._breaker.record_failure(f"{day} {step}: {exc}", kind)

    async def _report_ingest_error(self, day: date, exc: BaseException) -> None:
        from src.infrastructure.rclone import KIND_LABELS, classify_exception, exception_hint

        if self._notify is None:
            return
        if _is_duckdb_oom(exc):
            label, hint = "bellek", DUCKDB_OOM_HINT
        else:
            kind = classify_exception(exc)
            label, hint = KIND_LABELS.get(kind, kind), exception_hint(exc)
        detail = (
            f"{day}: rclone indirmesi dışında bir adım (özetleme / depoya yazma) başarısız; B2 indirme yolu "
            f"kapatılmadı, gün {B2_RETRY_AFTER_INGEST_ERROR.total_seconds() / 3600:.0f} saat sonra yeniden "
            f"denenir. Hata ({label}): {type(exc).__name__}: {str(exc)[:300]}"
            + (f" — {hint}" if hint else "")
        )
        try:
            await self._notify("warning", INGEST_ERROR_TITLE, detail)
        except Exception:
            logger.exception("backfill: işleme hatası bildirimi gönderilemedi")

    async def fetch(self, day: date) -> None:
        from src.infrastructure.rclone import RcloneError

        key = B2_TRIED_KEY.format(day=day.isoformat())
        base = Path(self._seg.tmp_dir) / "segfc_ingest"
        t0 = time.monotonic()
        # Job zaman aşımında iptal edilirse indirme thread'de sürer; işaret, sonraki turların aynı günü
        # paralel başlatmasını (Pi'de iki DuckDB) B2_RETRY_AFTER_ERROR boyunca engeller.
        await self._redis.set(key, B2_IN_PROGRESS, ex=int(B2_RETRY_AFTER_ERROR.total_seconds()))
        try:
            stats = await asyncio.to_thread(_ingest_day, self._archive, self._seg, self._store, day, base)
        except RcloneError as exc:
            logger.error("backfill: %s B2'den indirilemedi: %s", day, exc)
            await self._redis.set(key, f"error:{type(exc).__name__}", ex=int(B2_RETRY_AFTER_ERROR.total_seconds()))
            await self._record_rclone_failure(day, exc, "indirme")
            return
        except Exception as exc:
            logger.exception("backfill: %s B2 günü işlenemedi (rclone dışı hata; indirme yolu kapatılmadı)", day)
            await self._redis.set(key, f"error:{type(exc).__name__}",
                                  ex=int(B2_RETRY_AFTER_INGEST_ERROR.total_seconds()))
            await self._report_ingest_error(day, exc)
            return
        if self._breaker is not None:
            await self._breaker.record_success()
        await self._redis.set(key, json.dumps(stats, default=str), ex=int(self._tried_ttl(day).total_seconds()))
        if stats.get("days_missing"):
            logger.warning("backfill: B2'de %s için arşiv dosyası yok", day)
        logger.info("backfill: %s B2'den depoyla birleştirildi (%d bin satırı, %d yeni, eksik saatler %s, %.1fs)",
                    day, stats.get("rows", 0), stats.get("rows_added", 0),
                    stats.get("missing_hours", {}).get(day.isoformat(), []), time.monotonic() - t0)


async def materialize_location_measurements(ctx: dict) -> int | bool:
    """Son MATERIALIZE_HOURS tam saati (geç kalan bin'ler için önceki saat de) upsert eder."""
    from src.infrastructure.database.connection import AsyncSessionLocal

    hi = floor_hour(_utcnow())
    lo = hi - timedelta(hours=MATERIALIZE_HOURS)
    try:
        n = await materialize_range(AsyncSessionLocal, lo, hi)
    except Exception:
        logger.exception("materialize_location_measurements başarısız (%s → %s)", lo, hi)
        return False
    logger.info("materialize_location_measurements: %s → %s, %d satır", lo.isoformat(), hi.isoformat(), n)
    return n


async def backfill_location_measurements(ctx: dict) -> dict | bool:
    from config.settings import get_settings
    from src.infrastructure.cache.redis_manager import get_redis
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.segment_forecast.store import BinStore

    from src.infrastructure.notify import Level
    from src.services.b2_download_breaker import DownloadBreaker
    from src.services.monitor_worker import build_alert_manager

    settings = get_settings()
    now = _utcnow()
    hi = floor_hour(now)
    lo = hi - timedelta(days=BACKFILL_DAYS)
    store = BinStore(settings.segment_forecast.bins_dir)
    redis = await get_redis()
    alerts = build_alert_manager(redis, settings)

    async def notify(level: str, title: str, detail: str) -> None:
        await alerts.notify_event(Level(level), title, detail)

    breaker = DownloadBreaker(redis, now, notify)
    local = LocalArchiveFetcher(redis, settings.archive, settings.segment_forecast, store, now)
    b2 = ArchiveB2Fetcher(redis, settings.archive, settings.segment_forecast, store, now, breaker,
                          notify=notify)
    t0 = time.monotonic()
    try:
        report = await backfill_missing(
            AsyncSessionLocal, lo, hi, store, b2, B2_DAYS_PER_RUN, local=local, local_budget=LOCAL_DAYS_PER_RUN,
        )
    except Exception:
        logger.exception("backfill_location_measurements başarısız")
        return False
    f = report.filled
    logger.info(
        "backfill_location_measurements: eksik %d → %d (15m %d, depo %d, yerel arşiv %d, B2 %d; "
        "yerel günü %s, B2 günü %s), %.1fs",
        report.missing_before, report.missing_after, f["segment_traffic_15m"], f["bin_store"],
        f["local_archive"], f["b2"], report.local_days or "-", report.b2_days or "-", time.monotonic() - t0,
    )
    return report.as_dict()


async def location_startup_catchup(ctx: dict) -> dict:
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.services.segment_forecast_worker import aggregate_segment_bins_catchup

    t0 = time.monotonic()
    out: dict[str, Any] = {}
    try:
        out["bins"] = await aggregate_segment_bins_catchup()
    except Exception:
        logger.exception("Açılış catch-up: 15 dk özet başarısız")
    out["bins_seconds"] = round(time.monotonic() - t0, 1)
    hi = floor_hour(_utcnow())
    try:
        out["measurements"] = await materialize_range(
            AsyncSessionLocal, hi - timedelta(hours=STARTUP_MATERIALIZE_HOURS), hi
        )
    except Exception:
        logger.exception("Açılış catch-up: lokasyon ölçümleri başarısız")
    out["seconds"] = round(time.monotonic() - t0, 1)
    logger.info("Açılış catch-up bitti: %s", out)
    return out


async def enqueue_startup_catchup(ctx: dict) -> None:
    """ARQ on_startup bitene kadar hiçbir cron çalışmaz; catch-up'ı beklemeden kuyruğa at."""
    redis = ctx.get("redis")
    if redis is None:
        logger.warning("Açılış catch-up kuyruğa atılamadı: ctx['redis'] yok")
        return
    try:
        await redis.enqueue_job(STARTUP_CATCHUP_JOB)
        logger.info("Açılış catch-up kuyruğa atıldı")
    except Exception:
        logger.exception("Açılış catch-up kuyruğa atılamadı")


# ── Eşleme koruması (plan 3.3) ───────────────────────────────────────────────

MAPPING_ALERT_KEY = "location_mapping:{code}"
BULK_ALERT_KEY = "location_mapping:_bulk"
SWAP_ALERT_KEY = "location_swap:{code}"
# Son takas kontrolünün sonucu (günlük özet okur)
SWAP_LAST_KEY = "location_swap:last"
SWAP_LAST_TTL = timedelta(days=3)

_GUARD_LOCATIONS_SQL = """
    SELECT id, code, lat, lon, segment_ids, segment_bearing
    FROM traffic_locations
    WHERE is_active AND segment_ids IS NOT NULL AND cardinality(segment_ids) > 0
    ORDER BY id
"""
_COVERAGE_SQL = """
    SELECT
        (SELECT count(DISTINCT t.segment_id) FROM segment_traffic_15m t
         JOIN segment_geometry g ON g.segment_id = t.segment_id
         WHERE t.bin_start >= :since AND t.bin_start < :now AND t.speed_kmh IS NOT NULL) AS live,
        (SELECT count(*) FROM segment_geometry) AS geometry
"""
_GEOMETRY_IDS_SQL = "SELECT segment_id FROM segment_geometry WHERE segment_id = ANY(:ids)"
_LIVE_IDS_SQL = """
    SELECT DISTINCT segment_id FROM segment_traffic_15m
    WHERE segment_id = ANY(:ids) AND bin_start >= :since AND bin_start < :now AND speed_kmh IS NOT NULL
"""
_ALL_GEOMETRY_SQL = "SELECT segment_id, coordinates, district FROM segment_geometry"
_REMAP_SQL = """
    UPDATE traffic_locations SET segment_ids = :new, mapping_updated_at = now()
    WHERE id = :id AND segment_ids = :old
"""
_SWAP_ROWS_SQL = """
    WITH p AS (
        SELECT DISTINCT ON (location_id, target_time) location_id, target_time, predicted_speed
        FROM predictions
        WHERE location_id IN (:f, :b) AND horizon_hours = :h AND predicted_speed IS NOT NULL
          AND target_time >= :lo AND target_time < :hi AND created_at >= :created_lo
        ORDER BY location_id, target_time, created_at DESC
    ),
    a AS (
        SELECT location_id, time, average_speed FROM traffic_measurements
        WHERE location_id IN (:f, :b) AND source = 'tkm_segment' AND time >= :lo AND time < :hi
    )
    SELECT pf.predicted_speed, pb.predicted_speed, af.average_speed, ab.average_speed
    FROM p pf
    JOIN p pb ON pb.location_id = :b AND pb.target_time = pf.target_time
    JOIN a af ON af.location_id = :f AND af.time = pf.target_time
    JOIN a ab ON ab.location_id = :b AND ab.time = pf.target_time
    WHERE pf.location_id = :f
"""


def _coords(value: Any) -> list[tuple[float, float]]:
    points = json.loads(value) if isinstance(value, str) else value
    return [(float(p[0]), float(p[1])) for p in points]


async def _segment_ids(session: Any, sql: str, **params: Any) -> set[int]:
    from sqlalchemy import text

    return {int(r[0]) for r in (await session.execute(text(sql), params)).all()}


async def guard_mappings(
    session_factory: Any, alerts: Any, now: datetime, *, min_coverage: float, max_remaps: int,
) -> dict:
    """Segmenti geometriden düşen ya da 24 saattir verisiz lokasyonu yeniden eşler (warning olayı);
    uygun aday yoksa eşlemeye dokunmaz, critical alarm açık kalır.

    Kapsama kapısı (segment_geometry'de olup son 24 saatte verisi gelen segment / geometrideki segment):
    TKM son 24 saatte kısmi geldiyse (kapsama < min_coverage) hiçbir şey yazılmaz ve
    hiçbir alarm resolve edilmez. Toplu sınır: aynı turda max_remaps'ten fazla lokasyon kırıksa
    hiçbiri yeniden eşlenmez, tek critical (BULK_ALERT_KEY) gider."""
    from sqlalchemy import text

    from src.infrastructure.notify import Level
    from src.services.location_guard import (
        LIVE_WINDOW, MAX_DISTANCE_M, LocationMapping, coverage_ratio, lost_segments, plan_remap, too_many_broken,
    )
    from src.services.location_mapping import find_candidates

    since = now - LIVE_WINDOW
    async with session_factory() as session:
        n_live, n_geometry = (await session.execute(text(_COVERAGE_SQL), {"since": since, "now": now})).one()
        coverage = coverage_ratio(int(n_live), int(n_geometry))
        if coverage < min_coverage:
            logger.warning("sync_location_segments: kapsama %%%.0f (%d / %d segment) < %%%.0f; TKM kısmi ya da "
                           "geometri eksik, kontrol atlandı (eşlemeler ve alarmlar olduğu gibi)",
                           100 * coverage, n_live, n_geometry, 100 * min_coverage)
            return {"skipped": f"kapsama %{100 * coverage:.0f}", "coverage": round(coverage, 3)}
        mappings = [
            LocationMapping(r.id, r.code, float(r.lat), float(r.lon), tuple(int(x) for x in r.segment_ids),
                            None if r.segment_bearing is None else float(r.segment_bearing))
            for r in (await session.execute(text(_GUARD_LOCATIONS_SQL))).all()
        ]
        ids = sorted({s for m in mappings for s in m.segment_ids})
        in_geometry = await _segment_ids(session, _GEOMETRY_IDS_SQL, ids=ids)
        live = await _segment_ids(session, _LIVE_IDS_SQL, ids=ids, since=since, now=now)

    out: dict[str, Any] = {"checked": len(mappings), "coverage": round(coverage, 3), "remapped": [], "unresolved": []}
    broken = [(m, lost) for m in mappings if (lost := lost_segments(m, in_geometry, live))]
    for m in mappings:
        if all(m is not b for b, _ in broken):
            await alerts.resolve(MAPPING_ALERT_KEY.format(code=m.code))
    if too_many_broken(len(broken), max_remaps):
        codes = [m.code for m, _ in broken]
        await alerts.fire(
            BULK_ALERT_KEY, Level.CRITICAL, f"{len(codes)} lokasyon eşlemesi aynı anda kayıp",
            f"{len(codes)} lokasyon aynı anda kayıp; muhtemelen kaynak/geometri sorunu; eşlemeler değiştirilmedi: "
            + ", ".join(f"{m.code} {list(lost)}" for m, lost in broken),
        )
        out["bulk"] = codes
        return out
    await alerts.resolve(BULK_ALERT_KEY)
    if not broken:
        return out

    async with session_factory() as session:
        geometry = [(int(r.segment_id), _coords(r.coordinates), r.district)
                    for r in (await session.execute(text(_ALL_GEOMETRY_SQL))).all()]
    for m, lost in broken:
        candidates = find_candidates((m.lat, m.lon), geometry, MAX_DISTANCE_M)
        async with session_factory() as session:
            live_candidates = await _segment_ids(
                session, _LIVE_IDS_SQL, ids=[c.segment_id for c in candidates], since=since, now=now,
            )
        plan = plan_remap(m, lost, candidates, live_candidates)
        key = MAPPING_ALERT_KEY.format(code=m.code)
        if plan.new_ids is None:
            await alerts.fire(key, Level.CRITICAL, f"Lokasyon eşlemesi kayıp: {m.code}", plan.describe())
            out["unresolved"].append(m.code)
            continue
        async with session_factory() as session:
            result = await session.execute(
                text(_REMAP_SQL), {"id": m.id, "new": list(plan.new_ids), "old": list(m.segment_ids)},
            )
            await session.commit()
        if not result.rowcount:
            logger.warning("sync_location_segments: %s eşlemesi bu sırada değişmiş, atlandı", m.code)
            continue
        await alerts.notify_event(Level.WARNING, f"Lokasyon eşlemesi değişti: {m.code}", plan.describe())
        await alerts.resolve(key)
        out["remapped"].append({"code": m.code, "old": list(m.segment_ids), "new": list(plan.new_ids)})
    return out


async def check_direction_swaps(session_factory: Any, alerts: Any, now: datetime, redis: Any = None) -> list[dict]:
    """SWAP_WATCH çiftleri: iki yönün canlı MAE'si (24 sa tahmin) takaslı eşlemeninkinden kötüyse warning.

    Çiftin bir yönünün aktif modeli tkm_segment ile yeniden eğitilmişse model eşlenen yönün verisini öğrenmiştir
    ve takası göremez; karar o zaman 2025 dedektör profiline göre verilir (direction_profile.check_pairs).
    Sonuç günlük özet için Redis'e (SWAP_LAST_KEY) yazılır."""
    from sqlalchemy import text

    from config.settings import get_settings
    from src.data.repositories.model_registry_repository import ModelRegistryRepository
    from src.infrastructure.notify import Level
    from src.services.direction_profile import SUSPECT, check_pairs
    from src.services.location_guard import SWAP_HORIZON_HOURS, SWAP_WATCH, SWAP_WINDOW, swap_check
    from src.services.model_store import SOURCE_TKM

    hi = floor_hour(now)
    lo = hi - SWAP_WINDOW
    out = []
    async with session_factory() as session:
        ids = {r.code: r.id for r in (await session.execute(text(
            "SELECT id, code FROM traffic_locations WHERE is_active AND segment_ids IS NOT NULL"
        ))).all()}
        active = await ModelRegistryRepository(session, get_settings().prediction.default_model).active_by_location()
        watched = {c: ids[c] for pair in SWAP_WATCH for c in pair if c in ids}
        try:
            profiles = {r.forward: r for r in await check_pairs(session, watched, hi)}
        except Exception:
            logger.exception("sync_location_segments: dedektör profili karşılaştırması başarısız")
            profiles = {}
        for forward, backward in SWAP_WATCH:
            if forward not in ids or backward not in ids:
                continue
            rows = (await session.execute(text(_SWAP_ROWS_SQL), {
                "f": ids[forward], "b": ids[backward], "h": SWAP_HORIZON_HOURS, "lo": lo, "hi": hi,
                "created_lo": lo - timedelta(hours=SWAP_HORIZON_HOURS + 1),
            })).all()
            check = swap_check(forward, backward, rows)
            profile = profiles.get(forward)
            retrained = any(
                (a := active.get(ids[code])) is not None and a.source == SOURCE_TKM for code in (forward, backward)
            )
            entry = check.as_dict()
            entry["profile"] = profile.as_dict() if profile else None
            entry["basis"] = "dedektör profili" if retrained else "tahmin"
            out.append(entry)
            logger.info("sync_location_segments: yön takası kontrolü — %s · %s", check.describe(),
                        profile.describe() if profile else "dedektör profili yok")
            if retrained:
                suspect, enough = profile is not None and profile.decision == SUSPECT, profile is not None
                detail = profile.describe() if profile else ""
            else:
                suspect, enough, detail = check.suspect, check.enough, check.describe()
            key = SWAP_ALERT_KEY.format(code=forward)
            if suspect:
                await alerts.fire(key, Level.WARNING, f"Gidiş/dönüş takası şüphesi: {forward}",
                                  detail + ". Eşlemeyi haritada doğrula (docs/ops.md).")
            elif enough:
                await alerts.resolve(key)
    if redis is not None:
        await redis.set(SWAP_LAST_KEY, json.dumps({"checked_at": now.isoformat(), "pairs": out}, default=str),
                        ex=int(SWAP_LAST_TTL.total_seconds()))
    return out


async def sync_location_segments(ctx: dict) -> dict | bool:
    from config.settings import get_settings
    from src.infrastructure.cache.redis_manager import get_redis
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.services.monitor_worker import build_alert_manager

    settings = get_settings()
    now = _utcnow()
    redis = await get_redis()
    alerts = build_alert_manager(redis, settings)
    guard = settings.location_guard
    try:
        out = await guard_mappings(AsyncSessionLocal, alerts, now,
                                   min_coverage=guard.min_coverage, max_remaps=guard.max_remaps)
        out["swap"] = await check_direction_swaps(AsyncSessionLocal, alerts, now, redis)
    except Exception:
        logger.exception("sync_location_segments başarısız")
        return False
    logger.info("sync_location_segments: %s", out)
    return out
