"""
FastAPI Ana Uygulama — Istanbul Trafik Tahmin API'si
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from config.settings import get_settings
from src.api.v1.routes import health, predictions, traffic, segments, admin
from src.infrastructure.cache.redis_manager import close_redis, get_redis
from src.infrastructure.database.connection import check_db_connection

settings = get_settings()
logger = structlog.get_logger()


# --- Lifespan (startup / shutdown) ---
@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[type-arg]
    """Uygulama baslarken ve kapanirken calisir."""
    logger.info("Istanbul Traffic Prediction API starting up...",
                env=settings.app.app_env, version=settings.app.app_version)
    await get_redis()
    logger.info("Services initialized (ARQ worker runs as separate process)")
    yield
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
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)

# --- Routes ---
app.include_router(health.router,       prefix=settings.app.api_prefix, tags=["Health"])
app.include_router(predictions.router,  prefix=settings.app.api_prefix, tags=["Predictions"])
app.include_router(traffic.router,      prefix=settings.app.api_prefix, tags=["Traffic"])
app.include_router(segments.router,     prefix=settings.app.api_prefix, tags=["Segments"])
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
