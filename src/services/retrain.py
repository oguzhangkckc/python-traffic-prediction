"""Haftalık lokasyon modeli yeniden eğitimi (Faz 5.3); job: model_worker.retrain_location_models,
elle: python -m src.scripts.retrain_models.

  1. Derin geçmişin eksik saatleri backfill_missing ile (15m → bin deposu → yerel arşiv → B2; B2 tur başına
     RETRAIN_B2_DAYS_PER_RUN gün, saatlik backfill'le aynı backfill:b2_tried:<gün> işareti)
  2. model_registry'de satırı olmayan lokasyonun imajdaki 1.0.0 modeli şampiyon olarak kaydedilir
     (metrics.source = detector-2025); aktif satır yoksa aktif olur
  3. Yön kapısı: 2025 dedektör profiline karşı takas şüphesi olan çiftte challenger terfi etmez
  4. Lokasyon başına: < RETRAIN_MIN_HISTORY_DAYS gün geçmiş → atla. (a) yakın dönem (backtest öncesi
     RETRAIN_RECENT_DAYS gün) ve (b) tüm geçmiş varyantları son RETRAIN_BACKTEST_DAYS günde şampiyon ve
     mevsimsel profille karşılaştırılır (backtest.py). Terfi: seçilen varyant backtest penceresi dahil
     yeniden eğitilir, MODELS_DIR'e yazılır, registry'de aktif olur (çalışan process'ler restart'sız alır)
  5. Sürüm sınırı (detector-2025 satırı sayılmaz, dosyası imajda);
     B2 yedeği <ARCHIVE_B2_REMOTE>/models/<KOD>/<sürüm>/
"""

from __future__ import annotations

import asyncio
import logging
import resource
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import numpy as np
import pandas as pd
from sqlalchemy import text

from src.services import backtest as bt
from src.services.model_store import (
    BUNDLED_DIR,
    DETECTOR_TRAINED_AT,
    DETECTOR_VERSION,
    SOURCE_DETECTOR,
    SOURCE_TKM,
    ActiveModel,
    backup_remote_dir,
    find_version,
    model_roots,
    new_version,
    remove_version_files,
    resolve_artifact,
    save_version,
    version_files,
    version_of,
)
from src.services.training_data import (
    Calendar,
    WeatherFetch,
    archive_weather,
    build_features,
    fit_state,
    history_days,
    hourly_grid,
    load_series,
    local_index,
    prune_weather_cache,
    weather_frame,
)

logger = logging.getLogger(__name__)

HOUR = timedelta(hours=1)
SUPPORTED_MODEL = "lightgbm"
FAIL_STREAK_KEY = "retrain:fail_streak"
LAST_REPORT_KEY = "retrain:last_report"
REPORT_TTL = timedelta(days=60)
FAIL_ALERT_KEY = "retrain_failed"
# Derin geçmişte B2'den denenmiş gün (bulunsun bulunmasın) bu süre yeniden denenmez
DEEP_B2_TRIED_TTL = timedelta(days=120)

PROMOTED, WOULD_PROMOTE, KEPT, SKIPPED, ERROR = "terfi", "terfi ederdi", "şampiyon kaldı", "atlandı", "hata"

_LOCATIONS_SQL = text("""
    SELECT id, code, lat, lon FROM traffic_locations
    WHERE is_active AND segment_ids IS NOT NULL ORDER BY code
""")

ChampionLoader = Callable[[str, "ActiveModel | None"], tuple[Any, Any]]
BackupFn = Callable[[list[Path], str, Any], Awaitable[list[str]]]


@dataclass
class LocationRow:
    id: int
    code: str
    lat: float
    lon: float


@dataclass
class Evaluation:
    history_days: int
    end: str
    origins: int
    variants: dict[str, dict[str, Any]]
    champion: dict[str, Any] | None
    profile: dict[str, Any]
    chosen: str | None
    promote: bool
    reason: str
    weather_missing: int
    final_samples: int = 0


@dataclass
class LocationResult:
    code: str
    status: str
    detail: str
    history_days: int = 0
    champion_version: str | None = None
    new_version: str | None = None
    evaluation: dict[str, Any] | None = None
    backup: str | None = None
    seconds: float = 0.0

    def line(self) -> str:
        ev = self.evaluation or {}
        champ, chosen = ev.get("champion"), (ev.get("variants") or {}).get(ev.get("chosen") or "", {})
        cand = chosen.get("scores")
        parts = [f"{self.code}: {self.status}"]
        if cand:
            parts.append(f"challenger({ev.get('chosen')}) {cand['mae1']:.1f}/{cand['mae24']:.1f}")
        if champ:
            parts.append(f"şampiyon {champ['mae1']:.1f}/{champ['mae24']:.1f}")
        prof = ev.get("profile")
        if prof and np.isfinite(prof.get("mae1", np.nan)):
            parts.append(f"profil {prof['mae1']:.1f}/{prof['mae24']:.1f}")
        text_ = " · ".join(parts)
        return f"{text_} — {self.detail}" if self.detail else text_


@dataclass
class RetrainReport:
    started_at: str
    dry_run: bool
    results: list[LocationResult] = field(default_factory=list)
    backfill: dict[str, Any] | None = None
    direction: list[dict[str, Any]] = field(default_factory=list)
    direction_error: str | None = None
    champions_registered: list[str] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)
    backups_retried: dict[str, str] = field(default_factory=dict)
    seconds: float = 0.0
    peak_rss_mb: float = 0.0
    error: str | None = None

    @property
    def failed(self) -> bool:
        """Tur başarısız: genel hata ya da değerlendirilmesi gereken lokasyonların hepsi hata."""
        if self.error:
            return True
        tried = [r for r in self.results if r.status != SKIPPED]
        return bool(tried) and all(r.status == ERROR for r in tried)

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["failed"] = self.failed
        return out

    def summary(self) -> str:
        statuses = (PROMOTED, WOULD_PROMOTE, KEPT, SKIPPED, ERROR)
        counts = {s: sum(r.status == s for r in self.results) for s in statuses}
        promoted = (f"terfi ederdi {counts[WOULD_PROMOTE]}" if self.dry_run else f"terfi {counts[PROMOTED]}")
        head = (f"{len(self.results)} lokasyon: {promoted}, şampiyon kaldı {counts[KEPT]}, "
                f"atlandı {counts[SKIPPED]}, hata {counts[ERROR]} · {self.seconds / 60:.1f} dk, "
                f"tepe bellek {self.peak_rss_mb:.0f} MB")
        lines = [head] + [r.line() for r in self.results]
        if self.direction_error:
            lines.append(f"Yön kapısı çalışmadı: {self.direction_error}")
        if self.error:
            lines.append(f"Hata: {self.error}")
        return "\n".join(lines)


def peak_rss_mb() -> float:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024


def _variant_days(index: pd.DatetimeIndex) -> int:
    return int(pd.Index(local_index(index).date).nunique()) if len(index) else 0


def evaluate_location(
    speed: pd.Series, weather_for: Callable[[pd.DatetimeIndex], tuple[pd.DataFrame, int]],
    champion: tuple[Any, Any] | None, cfg: Any, end: pd.Timestamp, make_model: Callable[[], Any],
    swap_suspect: bool = False, train_final: bool = True,
) -> tuple[Evaluation, tuple[Any, Any] | None]:
    """Senkron, CPU: varyantlar + şampiyon + profil backtest'i, terfi kararı, gerekirse son eğitim.
    speed: ölçülen saatler (UTC); end: backtest penceresinin sonu (son ölçümün ertesi saati ya da şimdi)."""
    start = speed.index.min().floor("h")
    grid = hourly_grid(start, end + bt.STEPS * HOUR)
    y = speed.reindex(grid)
    calendar = Calendar.of(grid)
    weather, weather_missing = weather_for(grid)
    bt_lo = end - pd.Timedelta(days=cfg.backtest_days)
    window = bt.backtest_window(y, bt_lo, end)

    a_lo = max(start, bt_lo - pd.Timedelta(days=cfg.recent_days))
    candidates = [("a", a_lo)] + ([("b", start)] if start < a_lo else [])
    variants: dict[str, dict[str, Any]] = {}
    trained: dict[str, tuple[pd.Timestamp, bt.Scores]] = {}
    first_samples = None
    for name, lo in candidates:
        fe = fit_state(y[(y.index >= lo) & (y.index < bt_lo)])
        X, target = build_features(y, weather, calendar, fe).samples(lo, bt_lo)
        info: dict[str, Any] = {"train_from": lo.isoformat(), "samples": len(X), "days": _variant_days(X.index)}
        variants[name] = info
        if len(X) < cfg.min_samples:
            info["skipped"] = f"yetersiz örnek ({len(X)} < {cfg.min_samples})"
            continue
        if first_samples is not None and len(X) == first_samples:
            info["skipped"] = "(a)'ya göre ek örnek yok"
            continue
        first_samples = len(X) if first_samples is None else first_samples
        model = make_model()
        model.train(X, target, holdout=0)
        scores = bt.score(bt.recursive_forecast(model, fe, y, weather, calendar, window), window)
        info["scores"] = scores.as_dict()
        trained[name] = (lo, scores)

    profile_fe = fit_state(y[(y.index >= a_lo) & (y.index < bt_lo)])
    profile = bt.score(bt.profile_forecast(profile_fe, calendar, window), window)
    champ_scores = None
    if champion is not None:
        champ_scores = bt.score(bt.recursive_forecast(champion[0], champion[1], y, weather, calendar, window), window)

    evaluation = Evaluation(
        history_days=history_days(speed), end=end.isoformat(), origins=window.size, variants=variants,
        champion=champ_scores.as_dict() if champ_scores else None, profile=profile.as_dict(), chosen=None,
        promote=False, reason="", weather_missing=weather_missing,
    )
    if not trained:
        evaluation.reason = "eğitilebilir varyant yok"
        return evaluation, None
    chosen = min(trained, key=lambda k: (trained[k][1].score if np.isfinite(trained[k][1].score) else np.inf, k))
    decision = bt.decide(trained[chosen][1], champ_scores, profile, cfg.min_improvement, swap_suspect)
    evaluation.chosen, evaluation.promote, evaluation.reason = chosen, decision.promote, decision.reason
    if not (decision.promote and train_final):
        return evaluation, None

    lo = trained[chosen][0]
    fe = fit_state(y[(y.index >= lo) & (y.index < end)])
    X, target = build_features(y, weather, calendar, fe).samples(lo, end)
    model = make_model()
    model.train(X, target, holdout=0)
    evaluation.final_samples = len(X)
    return evaluation, (model, fe)


async def load_locations(session: Any, codes: list[str] | None = None) -> list[LocationRow]:
    rows = (await session.execute(_LOCATIONS_SQL)).all()
    out = [LocationRow(r.id, r.code, float(r.lat), float(r.lon)) for r in rows]
    return [loc for loc in out if codes is None or loc.code in codes]


async def register_detector_champions(repo: Any, locations: list[LocationRow], model_name: str) -> list[str]:
    """Registry'de hiç satırı olmayan lokasyonun imajdaki 1.0.0 modelini şampiyon olarak kaydeder."""
    registered = []
    for loc in locations:
        if await repo.versions(loc.id):
            continue
        if find_version([BUNDLED_DIR], model_name, loc.code, DETECTOR_VERSION) is None:
            continue
        await repo.register(loc.id, loc.code, DETECTOR_VERSION, {"source": SOURCE_DETECTOR, "data_until": "2025-11-30"},
                            trained_at=DETECTOR_TRAINED_AT)
        if await repo.active(loc.id) is None:
            await repo.activate(loc.id, DETECTOR_VERSION)
        registered.append(loc.code)
    return registered


async def prune_versions(repo: Any, loc: LocationRow, models_dir: Path, model_name: str, keep: int) -> list[str]:
    """TKM sürümlerinden en yeni `keep` tanesi ve aktif olan kalır; detector-2025 satırı hiç silinmez."""
    versions = [v for v in await repo.versions(loc.id) if v.source != SOURCE_DETECTOR]
    removed = []
    for v in versions[keep:]:
        if v.is_active:
            continue
        await repo.delete(loc.id, v.version)
        remove_version_files(models_dir, model_name, loc.code, v.version)
        removed.append(f"{loc.code}@{v.version}")
    return removed


async def backup_one(repo: Any, loc_id: int, code: str, version: str, models_dir: Path, model_name: str,
                     archive: Any, backup: BackupFn, now: datetime) -> str:
    files = version_files(models_dir, model_name, code, version)
    if not files:
        return "dosya yok"
    remote_dir = backup_remote_dir(archive.b2_remote, code, version)
    try:
        mismatched = await backup(files, remote_dir, archive)
    except Exception as exc:
        logger.warning("model yedeği başarısız: %s@%s → %s: %s", code, version, remote_dir, exc)
        return f"başarısız: {type(exc).__name__}: {str(exc)[:200]}"
    if mismatched:
        return f"doğrulanamadı: {', '.join(mismatched)}"
    await repo.mark_backup_verified(loc_id, version, now)
    return "doğrulandı"


def _default_make_model(model_name: str, version: str) -> Callable[[], Any]:
    from src.models.model_factory import ModelFactory

    return lambda: ModelFactory.create(model_name, version=version)


def _default_load_champion(code: str, active: ActiveModel | None) -> tuple[Any, Any]:
    from src.services.model_loader import load_model_for_location

    return load_model_for_location(code, active)


async def _direction_gate(session: Any, locations: list[LocationRow], now: datetime,
                          report: RetrainReport) -> set[str]:
    from src.services.direction_profile import SUSPECT, check_pairs

    try:
        results = await check_pairs(session, {loc.code: loc.id for loc in locations}, now)
    except Exception as exc:
        logger.exception("retrain: yön kapısı çalışmadı")
        report.direction_error = f"{type(exc).__name__}: {exc}"
        return set()
    report.direction = [r.as_dict() for r in results]
    for r in results:
        logger.info("retrain: yön kapısı — %s", r.describe())
    return {c for r in results if r.decision == SUSPECT for c in (r.forward, r.backward)}


async def run_backfill(session_factory: Any, settings: Any, redis: Any, now: datetime,
                       alerts: Any = None) -> dict[str, Any]:
    from src.infrastructure.notify import Level
    from src.segment_forecast.store import BinStore
    from src.services.b2_download_breaker import DownloadBreaker
    from src.services.location_measurements import backfill_missing, floor_hour
    from src.services.location_worker import LOCAL_DAYS_PER_RUN, ArchiveB2Fetcher, LocalArchiveFetcher

    store = BinStore(settings.segment_forecast.bins_dir)

    async def notify(level: str, title: str, detail: str) -> None:
        if alerts is not None:
            await alerts.notify_event(Level(level), title, detail)

    breaker = DownloadBreaker(redis, now, notify)
    local = LocalArchiveFetcher(redis, settings.archive, settings.segment_forecast, store, now)
    b2 = ArchiveB2Fetcher(redis, settings.archive, settings.segment_forecast, store, now, breaker,
                          old_day_ttl=DEEP_B2_TRIED_TTL)
    lo = datetime.combine(settings.retrain.history_start, datetime.min.time(), tzinfo=timezone.utc)
    report = await backfill_missing(session_factory, lo, floor_hour(now), store, b2,
                                    settings.retrain.b2_days_per_run, local=local, local_budget=LOCAL_DAYS_PER_RUN)
    return report.as_dict()


async def run_retrain(
    session_factory: Any, settings: Any, now: datetime, *, redis: Any = None, alerts: Any = None,
    codes: list[str] | None = None, dry_run: bool = False, do_backfill: bool = True,
    fetch: WeatherFetch = archive_weather, make_model: Callable[[], Any] | None = None,
    load_champion: ChampionLoader = _default_load_champion, backup: BackupFn | None = None,
) -> RetrainReport:
    from src.data.repositories.model_registry_repository import ModelRegistryRepository
    from src.services.location_measurements import floor_hour

    cfg = settings.retrain
    model_name = settings.prediction.default_model
    models_dir = Path(settings.app.models_dir)
    report = RetrainReport(started_at=now.isoformat(), dry_run=dry_run)
    t0 = time.monotonic()
    try:
        if model_name != SUPPORTED_MODEL:
            raise RuntimeError(
                f"yeniden eğitim yalnız {SUPPORTED_MODEL} için (PREDICTION_DEFAULT_MODEL={model_name})")
        if not dry_run and models_dir.resolve() == BUNDLED_DIR.resolve():
            raise RuntimeError("MODELS_DIR imajdaki models_saved/ — yeni sürümler kalıcı volume'e yazılmalı "
                               "(prod: MODELS_DIR=/var/lib/traffic-archive/models)")
        if do_backfill and not dry_run and redis is not None:
            try:
                report.backfill = await run_backfill(session_factory, settings, redis, now, alerts)
            except Exception as exc:
                logger.exception("retrain: geçmiş backfill başarısız, mevcut veriyle devam")
                report.backfill = {"error": f"{type(exc).__name__}: {exc}"}

        version = new_version(now)
        make = make_model or _default_make_model(model_name, version)
        cache_dir = Path(settings.segment_forecast.tmp_dir) / "weather_cache"
        prune_weather_cache(cache_dir)
        lo = datetime.combine(cfg.history_start, datetime.min.time(), tzinfo=timezone.utc)
        hi = floor_hour(now)
        async with session_factory() as session:
            locations = await load_locations(session, codes)
            repo = ModelRegistryRepository(session, model_name)
            if not dry_run:
                report.champions_registered = await register_detector_champions(repo, locations, model_name)
                await session.commit()
            all_locations = await load_locations(session)
            suspects = await _direction_gate(session, all_locations, now, report)

        for loc in locations:
            result = await _retrain_one(
                session_factory, loc, model_name, models_dir, cfg, lo, hi, version, cache_dir, fetch, make,
                load_champion, loc.code in suspects, dry_run,
            )
            report.results.append(result)
            logger.info("retrain: %s", result.line())

        if not dry_run:
            await _after_promotions(session_factory, settings, report, model_name, models_dir, cfg, now,
                                    backup)
    except Exception as exc:
        logger.exception("retrain_location_models başarısız")
        report.error = f"{type(exc).__name__}: {exc}"
    report.seconds = round(time.monotonic() - t0, 1)
    report.peak_rss_mb = round(peak_rss_mb(), 1)
    return report


async def _retrain_one(
    session_factory: Any, loc: LocationRow, model_name: str, models_dir: Path, cfg: Any, lo: datetime,
    hi: datetime, version: str, cache_dir: Path, fetch: WeatherFetch, make: Callable[[], Any],
    load_champion: ChampionLoader, swap_suspect: bool, dry_run: bool,
) -> LocationResult:
    from src.data.repositories.model_registry_repository import ModelRegistryRepository

    t0 = time.monotonic()
    result = LocationResult(loc.code, ERROR, "")
    try:
        async with session_factory() as session:
            speed = await load_series(session, loc.id, lo, hi)
            active = await ModelRegistryRepository(session, model_name).active(loc.id)
        result.history_days = history_days(speed)
        if result.history_days < cfg.min_history_days:
            result.status = SKIPPED
            result.detail = f"geçmiş {result.history_days}/{cfg.min_history_days} gün"
            return result

        champion = None
        try:
            champion = load_champion(loc.code, active)
            path = resolve_artifact(model_roots(models_dir), model_name, loc.code, active)
            result.champion_version = (version_of(path.name, model_name, loc.code) if path else None) or (
                active.version if active else None)
        except FileNotFoundError:
            logger.warning("retrain: %s için şampiyon model dosyası yok", loc.code)

        end = min(pd.Timestamp(hi), speed.index.max() + pd.Timedelta(hours=1))
        today = pd.Timestamp(hi).tz_convert("Europe/Istanbul").date()

        def weather_for(grid: pd.DatetimeIndex) -> tuple[pd.DataFrame, int]:
            return weather_frame(loc.lat, loc.lon, grid, today, cache_dir, fetch)

        evaluation, final = await asyncio.to_thread(
            evaluate_location, speed, weather_for, champion, cfg, end, make, swap_suspect, not dry_run,
        )
        result.evaluation = asdict(evaluation)
        result.detail = evaluation.reason
        if not evaluation.promote:
            result.status = KEPT
            return result
        if dry_run:
            result.status = WOULD_PROMOTE
            return result
        if final is None:
            raise RuntimeError("terfi kararı var ama son eğitim yapılmadı")

        model, fe = final
        await asyncio.to_thread(save_version, model, fe, models_dir, loc.code, version)
        chosen = evaluation.variants[evaluation.chosen or ""]
        metrics = {
            "source": SOURCE_TKM, "variant": evaluation.chosen, "train_from": chosen["train_from"],
            "train_to": evaluation.end, "train_samples": evaluation.final_samples,
            "backtest": chosen.get("scores"), "champion": evaluation.champion,
            "champion_version": result.champion_version, "profile": evaluation.profile,
            "history_days": evaluation.history_days, "weather_missing_hours": evaluation.weather_missing,
        }
        async with session_factory() as session:
            repo = ModelRegistryRepository(session, model_name)
            await repo.register(loc.id, loc.code, version, metrics, trained_at=datetime.now(timezone.utc))
            if not await repo.activate(loc.id, version):
                raise RuntimeError(f"{loc.code}@{version} etkinleştirilemedi")
            await session.commit()
        result.status = PROMOTED
        result.new_version = version
    except Exception as exc:
        logger.exception("retrain: %s başarısız", loc.code)
        result.status = ERROR
        result.detail = f"{type(exc).__name__}: {str(exc)[:300]}"
    finally:
        result.seconds = round(time.monotonic() - t0, 1)
    return result


async def _after_promotions(session_factory: Any, settings: Any, report: RetrainReport, model_name: str,
                            models_dir: Path, cfg: Any, now: datetime, backup: BackupFn | None) -> None:
    from src.data.repositories.model_registry_repository import ModelRegistryRepository
    from src.services.model_store import backup_version

    backup = backup or backup_version
    promoted = {r.code: r for r in report.results if r.status == PROMOTED}
    async with session_factory() as session:
        repo = ModelRegistryRepository(session, model_name)
        locations = {loc.code: loc for loc in await load_locations(session)}
        for code in promoted:
            report.pruned += await prune_versions(repo, locations[code], models_dir, model_name,
                                                  cfg.keep_versions)
        await session.commit()

        if not settings.archive.enabled:
            for r in promoted.values():
                r.backup = "atlandı (ARCHIVE_ENABLED=false)"
            return
        for loc_id, code, version in await repo.pending_backups():
            status = await backup_one(repo, loc_id, code, version, models_dir, model_name, settings.archive,
                                      backup, now)
            await session.commit()
            if code in promoted and promoted[code].new_version == version:
                promoted[code].backup = status
            else:
                report.backups_retried[f"{code}@{version}"] = status


async def notify_report(report: RetrainReport, alerts: Any, redis: Any) -> None:
    """Özet info; lokasyon hatası ya da yedek sorunu warning; 2 ardışık başarısız tur critical."""
    import json

    from src.infrastructure.notify import Level

    streak = 1 if report.failed else 0
    if redis is not None and not report.dry_run:
        await redis.set(LAST_REPORT_KEY, json.dumps(report.as_dict(), default=str),
                        ex=int(REPORT_TTL.total_seconds()))
        if report.failed:
            streak = int(await redis.incr(FAIL_STREAK_KEY))
        else:
            await redis.set(FAIL_STREAK_KEY, 0)
    if alerts is None:
        return
    title = "Haftalık model yeniden eğitimi" + (" (dry-run)" if report.dry_run else "")
    await alerts.notify_info(title, report.summary())
    if report.failed and streak >= 2:
        await alerts.fire(
            FAIL_ALERT_KEY, Level.CRITICAL, f"Model yeniden eğitimi {streak} tur üst üste başarısız",
            report.error or "tüm lokasyonlar hata verdi; ayrıntı son raporda (Redis retrain:last_report)")
    elif report.failed:
        await alerts.notify_event(Level.WARNING, "Model yeniden eğitimi başarısız",
                                  report.error or "tüm lokasyonlar hata verdi")
    else:
        await alerts.resolve(FAIL_ALERT_KEY)
        errors = [r.line() for r in report.results if r.status == ERROR]
        if errors:
            await alerts.notify_event(Level.WARNING, "Model yeniden eğitiminde lokasyon hatası", "\n".join(errors))
    backup_problems = [f"{r.code}@{r.new_version}: {r.backup}" for r in report.results
                       if r.status == PROMOTED and r.backup and r.backup != "doğrulandı"
                       and not r.backup.startswith("atlandı")]
    backup_problems += [f"{k}: {v}" for k, v in report.backups_retried.items() if v != "doğrulandı"]
    if backup_problems:
        await alerts.notify_event(Level.WARNING, "Model yedeği B2'ye yüklenemedi (sonraki turda yeniden denenir)",
                                  "\n".join(backup_problems))
