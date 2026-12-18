"""Lokasyon modeli job'ları (Faz 5; zamanlamalar job_manager.py'de).

  retrain_location_models   haftalık Pazar 02:00 UTC  şampiyon/challenger yeniden eğitimi (retrain.py)
  compute_forecast_metrics  her gün 05:15 UTC         dünkü (ve son 7 günün) 1/6/24 sa tahmin MAE'si
                                                     → location_forecast_metrics + kötüleşme uyarısı
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def retrain_location_models(ctx: dict) -> dict | bool | None:
    from config.settings import get_settings
    from src.infrastructure.cache.redis_manager import get_redis
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.services.monitor_worker import build_alert_manager
    from src.services.retrain import notify_report, run_retrain

    settings = get_settings()
    if not settings.retrain.enabled:
        logger.info("retrain_location_models: RETRAIN_ENABLED=false, atlandı")
        return None
    redis = await get_redis()
    alerts = build_alert_manager(redis, settings)
    report = await run_retrain(AsyncSessionLocal, settings, _utcnow(), redis=redis, alerts=alerts)
    logger.info("retrain_location_models:\n%s", report.summary())
    try:
        await notify_report(report, alerts, redis)
    except Exception:
        logger.exception("retrain_location_models: bildirim/rapor kaydı başarısız")
    return False if report.failed else report.as_dict()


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
