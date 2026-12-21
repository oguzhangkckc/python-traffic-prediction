"""Lokasyon modeli job'ları (Faz 5; zamanlamalar job_manager.py'de).

  retrain_location_models   haftalık Pazar 02:00 UTC  şampiyon/challenger yeniden eğitimi (retrain.py), spawn
                                                     edilen alt süreçte (rapor ve tepe bellek oradan)
  compute_forecast_metrics  her gün 05:15 UTC         dünkü (ve son 7 günün) 1/6/24 sa tahmin MAE'si
                                                     → location_forecast_metrics + kötüleşme uyarısı
"""

from __future__ import annotations

import asyncio
import logging
import multiprocessing
import signal
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

CHILD_POLL_SECONDS = 2.0
CHILD_STOP_GRACE_SECONDS = 15.0
CHILD_FAILURE_TITLE = "Model yeniden eğitimi alt süreci sonuçsuz bitti"
OOM_SCORE_ADJ_PATH = Path("/proc/self/oom_score_adj")
CHILD_OOM_SCORE_ADJ = 1000


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _wait_child(proc: Any, conn: Any, stop: threading.Event) -> Any:
    """Alt süreçten tek sonuç bekler (süreç sonuç göndermeden biterse None); sonunda süreci toplar."""
    try:
        while not stop.is_set():
            if conn.poll(CHILD_POLL_SECONDS):
                try:
                    return conn.recv()
                except EOFError:
                    return None
            if not proc.is_alive():
                try:
                    return conn.recv() if conn.poll(0) else None
                except EOFError:
                    return None
        return None
    finally:
        conn.close()
        if stop.is_set() and proc.is_alive():
            proc.terminate()
        proc.join(CHILD_STOP_GRACE_SECONDS)
        if proc.is_alive():
            proc.kill()
            proc.join(5)


async def run_in_child(target: Callable[..., None], *args: Any, name: str = "retrain") -> tuple[Any, int | None]:
    """target(conn, *args)'ı spawn edilen ayrı süreçte çalıştırır → (conn'a gönderdiği sonuç ya da None, exit kodu).

    spawn: fork'ta ebeveynin (worker) belleği ve açık DB/Redis bağlantıları kopyalanırdı. Sürecin belleği iş
    bitince işletim sistemine döner; OOM killer en büyük süreç olarak alt süreci seçer, worker ayakta kalır.
    İptalde (job zaman aşımı) alt süreç sonlandırılır."""
    mp = multiprocessing.get_context("spawn")
    recv, send = mp.Pipe(duplex=False)
    proc = mp.Process(target=target, args=(send, *args), name=name, daemon=True)
    proc.start()
    send.close()
    stop = threading.Event()
    try:
        result = await asyncio.to_thread(_wait_child, proc, recv, stop)
    except asyncio.CancelledError:
        stop.set()
        if proc.is_alive():
            proc.terminate()
        raise
    return result, proc.exitcode


async def _retrain_in_child(now: datetime) -> dict[str, Any]:
    from config.settings import get_settings
    from src.infrastructure.cache.redis_manager import close_redis, get_redis
    from src.infrastructure.database.connection import AsyncSessionLocal, engine
    from src.services.monitor_worker import build_alert_manager
    from src.services.retrain import notify_report, run_retrain

    settings = get_settings()
    redis = await get_redis()
    try:
        alerts = build_alert_manager(redis, settings)
        report = await run_retrain(AsyncSessionLocal, settings, now, redis=redis, alerts=alerts)
        try:
            await notify_report(report, alerts, redis)
        except Exception:
            logger.exception("retrain_location_models: bildirim/rapor kaydı başarısız")
        return {"failed": report.failed, "summary": report.summary(), "report": report.as_dict()}
    finally:
        await close_redis()
        await engine.dispose()


def _prefer_oom_kill(path: Path = OOM_SCORE_ADJ_PATH) -> bool:
    """Konteyner belleği biterse çekirdek önce bu alt süreci seçsin, worker'ı (diğer job'lar) değil.
    Değeri yükseltmek yetki istemez; Linux dışında dosya yoktur."""
    try:
        path.write_text(str(CHILD_OOM_SCORE_ADJ))
    except OSError:
        return False
    return True


def _retrain_child(conn: Any, now_iso: str) -> None:
    """Spawn edilen alt süreç: yeniden eğitim turu + bildirim; tepe bellek (ru_maxrss) bu sürecin kendisi."""
    from src.infrastructure.logging.setup import setup_logging

    setup_logging()
    if _prefer_oom_kill():
        logger.info("retrain alt süreci: oom_score_adj=%d", CHILD_OOM_SCORE_ADJ)
    else:
        logger.warning("retrain alt süreci: oom_score_adj yazılamadı (%s)", OOM_SCORE_ADJ_PATH)
    try:
        result: dict[str, Any] = asyncio.run(_retrain_in_child(datetime.fromisoformat(now_iso)))
    except Exception as exc:
        logger.exception("retrain alt süreci başarısız")
        result = {"error": f"{type(exc).__name__}: {exc}"}
    try:
        conn.send(result)
    finally:
        conn.close()


async def _alert_child_failure(settings: Any, detail: str) -> None:
    from src.infrastructure.cache.redis_manager import get_redis
    from src.infrastructure.notify import Level
    from src.services.monitor_worker import build_alert_manager

    try:
        alerts = build_alert_manager(await get_redis(), settings)
        await alerts.notify_event(Level.WARNING, CHILD_FAILURE_TITLE, detail)
    except Exception:
        logger.exception("retrain_location_models: alt süreç hatası bildirilemedi")


async def retrain_location_models(ctx: dict) -> dict | bool | None:
    from config.settings import get_settings

    settings = get_settings()
    if not settings.retrain.enabled:
        logger.info("retrain_location_models: RETRAIN_ENABLED=false, atlandı")
        return None
    result, exitcode = await run_in_child(_retrain_child, _utcnow().isoformat())
    if not isinstance(result, dict) or "summary" not in result:
        error = result.get("error") if isinstance(result, dict) else None
        oom = "; SIGKILL — konteyner bellek sınırı (OOM) olabilir" if exitcode == -signal.SIGKILL else ""
        detail = error or f"alt süreç sonuç döndürmeden bitti (exit {exitcode}{oom}); worker etkilenmedi"
        logger.error("retrain_location_models: %s", detail)
        await _alert_child_failure(settings, detail)
        return False
    logger.info("retrain_location_models (alt süreç, exit %s):\n%s", exitcode, result["summary"])
    return False if result["failed"] else result["report"]


async def check_forecast_degradation(session: Any, alerts: Any, now: datetime) -> dict[str, Any]:
    from src.infrastructure.notify import Level
    from src.services.forecast_metrics import (
        ALERT_KEY,
        BASELINE_DAYS,
        DEGRADE_RATIO,
        RECENT_DAYS,
        degraded_locations,
        window_stats,
        yesterday,
    )

    bad, judged = degraded_locations(await window_stats(session, yesterday(now)))
    for code in sorted(judged):
        key = ALERT_KEY.format(code=code)
        if code in bad:
            await alerts.fire(
                key, Level.WARNING, f"Tahmin hatası kötüleşti: {code}",
                "; ".join(d.describe() for d in bad[code])
                + f". Eşik: son {RECENT_DAYS} gün MAE > önceki {BASELINE_DAYS} günün ×{DEGRADE_RATIO}. "
                "Eşleme, veri kaynağı ve son terfi edilen sürüm kontrol edilmeli (docs/ops.md).",
            )
        else:
            await alerts.resolve(key)
    return {"degraded": sorted(bad), "judged": len(judged)}


async def compute_forecast_metrics(ctx: dict) -> dict | bool:
    from config.settings import get_settings
    from src.infrastructure.cache.redis_manager import get_redis
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.services.forecast_metrics import compute_metrics
    from src.services.monitor_worker import build_alert_manager

    settings = get_settings()
    now = _utcnow()
    try:
        async with AsyncSessionLocal() as session:
            out = await compute_metrics(session, now)
            await session.commit()
            alerts = build_alert_manager(await get_redis(), settings)
            out.update(await check_forecast_degradation(session, alerts, now))
    except Exception:
        logger.exception("compute_forecast_metrics başarısız")
        return False
    logger.info("compute_forecast_metrics: %s", out)
    return out
