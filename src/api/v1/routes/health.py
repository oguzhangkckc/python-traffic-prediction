"""Health check endpoint — DB/Redis bağlantısı + monitor_system'in Redis'e yazdığı durum."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter
from pydantic import BaseModel, Field

from src.infrastructure.cache.redis_manager import check_redis_connection, get_redis
from src.infrastructure.database.connection import check_db_connection
from src.services.monitor_checks import DATA_STALE_AFTER
from src.services.monitor_worker import read_health_status

logger = logging.getLogger(__name__)
router = APIRouter()


class HealthResponse(BaseModel):
    status: str
    database: bool
    cache: bool
    version: str
    data_age_seconds: float | None = None
    archive_backlog_hours: float | None = None
    open_alerts: int | None = None
    jobs: dict[str, str | None] = Field(default_factory=dict)
    monitor_checked_at: str | None = None


def _data_is_stale(monitoring: dict) -> bool:
    age = monitoring.get("data_age_seconds")
    if age is None:
        # monitor çalıştı ama son 24 saatte hiç veri bulamadı
        return monitoring.get("monitor_checked_at") is not None
    return age > DATA_STALE_AFTER.total_seconds()


@router.get("/health", response_model=HealthResponse, summary="Sistem sağlık kontrolü")
async def health_check() -> HealthResponse:
    """
    Tüm bağlı servislerin durumunu döner.
    - **database**: TimescaleDB bağlantısı
    - **cache**: Redis bağlantısı
    - **data_age_seconds**: son başarılı TKM toplamasının yaşı (600 sn üstü → degraded)
    - **archive_backlog_hours**, **open_alerts**, **jobs**: monitor_system'in son turu
    """
    db_ok = await check_db_connection()
    redis_ok = await check_redis_connection()

    monitoring: dict = {}
    if redis_ok:
        try:
            monitoring = await read_health_status(await get_redis(), datetime.now(timezone.utc))
        except Exception as exc:
            logger.warning("health: izleme durumu okunamadı: %s", type(exc).__name__)

    healthy = db_ok and redis_ok and not _data_is_stale(monitoring)

    from config.settings import get_settings
    return HealthResponse(
        status="healthy" if healthy else "degraded",
        database=db_ok,
        cache=redis_ok,
        version=get_settings().app.app_version,
        **monitoring,
    )
