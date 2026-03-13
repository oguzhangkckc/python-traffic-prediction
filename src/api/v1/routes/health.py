"""Health check endpoint — DB ve Redis durumunu döner."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from src.infrastructure.cache.redis_manager import check_redis_connection
from src.infrastructure.database.connection import check_db_connection

router = APIRouter()


class HealthResponse(BaseModel):
    status: str
    database: bool
    cache: bool
    version: str


@router.get("/health", response_model=HealthResponse, summary="Sistem sağlık kontrolü")
async def health_check() -> HealthResponse:
    """
    Tüm bağlı servislerin durumunu döner.
    - **database**: TimescaleDB bağlantısı
    - **cache**: Redis bağlantısı
    """
    db_ok = await check_db_connection()
    redis_ok = await check_redis_connection()

    overall = "healthy" if all([db_ok, redis_ok]) else "degraded"

    from config.settings import get_settings
    return HealthResponse(
        status=overall,
        database=db_ok,
        cache=redis_ok,
        version=get_settings().app.app_version,
    )
