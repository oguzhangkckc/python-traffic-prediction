"""
FastAPI Ana Uygulama — Istanbul Trafik Tahmin API'si
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from config.settings import get_settings
from src.api.v1.routes import health, predictions, traffic, segments, segment_forecast, admin
from src.data.preprocessors.holiday_calendar import refresh_calendar_overrides
from src.infrastructure.cache.redis_manager import close_redis, get_redis
from src.services import admin_credentials

settings = get_settings()
logger = structlog.get_logger()


CALENDAR_REFRESH_SECONDS = 3600
CALENDAR_REFRESH_TIMEOUT_SECONDS = 15


async def _refresh_calendar() -> None:
    try:
        await asyncio.wait_for(refresh_calendar_overrides(), CALENDAR_REFRESH_TIMEOUT_SECONDS)
    except Exception as exc:
        # Tablo yoksa/DB düşmüşse takvim istisnasız (ya da son yüklenen istisnalarla) çalışır.
        logger.warning("Takvim istisnaları yüklenemedi", error=type(exc).__name__)


async def _report_admin_credentials() -> None:
    problems = admin_credentials.settings_problems(settings)
    if problems:
        logger.critical("Admin girişi kapalı: kimlik bilgileri production için uygun değil", problems=problems)
    try:
        await admin_credentials.write_report(
            await get_redis(), problems, settings.admin.credentials_enforce, datetime.now(timezone.utc)
        )
    except Exception as exc:
        logger.warning("Admin kimlik bilgisi raporu Redis'e yazılamadı", error=type(exc).__name__)


async def _hourly_loop() -> None:
    while True:
        await asyncio.sleep(CALENDAR_REFRESH_SECONDS)
        await _refresh_calendar()
        await _report_admin_credentials()


# --- Lifespan (startup / shutdown) ---
@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[type-arg]
    """Uygulama baslarken ve kapanirken calisir."""
    logger.info("Istanbul Traffic Prediction API starting up...",
                env=settings.app.app_env, version=settings.app.app_version)
    await get_redis()
    await _refresh_calendar()
    await _report_admin_credentials()
    calendar_task = asyncio.create_task(_hourly_loop())
    logger.info("Services initialized (ARQ worker runs as separate process)")
    yield
    calendar_task.cancel()
    with suppress(asyncio.CancelledError):
        await calendar_task
    await close_redis()
    logger.info("API shutting down")


# --- App Instance ---
app = FastAPI(
    title="Istanbul Trafik Tahmin API",
    description=(
        "Istanbul kopru ve kavsaklarinda 1-24 saat ileri tarihli "
        "trafik yogunlugu tahminleri. "
        "Hava durumu, tatil ve zaman feature'lariyla desteklenmektedir."
    ),
    version=settings.app.app_version,
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# --- Middleware ---
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.app.trusted_hosts)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.app.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

# --- Routes ---
app.include_router(health.router,       prefix=settings.app.api_prefix, tags=["Health"])
app.include_router(predictions.router,  prefix=settings.app.api_prefix, tags=["Predictions"])
app.include_router(traffic.router,      prefix=settings.app.api_prefix, tags=["Traffic"])
app.include_router(segments.router,     prefix=settings.app.api_prefix, tags=["Segments"])
app.include_router(segment_forecast.router, prefix=settings.app.api_prefix, tags=["Segment Forecast"])
app.include_router(admin.router,        prefix=settings.app.api_prefix, tags=["Admin"])


# --- Root ---
@app.get("/", include_in_schema=False)
async def root() -> JSONResponse:
    return JSONResponse({
        "name": "Istanbul Trafik Tahmin API",
        "version": settings.app.app_version,
        "docs": "/docs",
        "health": f"{settings.app.api_prefix}/health",
    })
