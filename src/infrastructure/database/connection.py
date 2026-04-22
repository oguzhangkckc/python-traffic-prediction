"""
SQLAlchemy async engine & session yönetimi.
Repository'ler bu modülden session alır.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from config.settings import get_settings

settings = get_settings()

# ─── Engine ──────────────────────────────────────────────────────────────────
engine = create_async_engine(
    settings.db.url,
    pool_size=settings.db.pool_size,
    max_overflow=settings.db.max_overflow,
    echo=settings.app.debug,          # SQL logları sadece dev'de
    pool_pre_ping=True,               # Stale connection'ları temizle
)

# ─── Session Factory ─────────────────────────────────────────────────────────
AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,           # Commit sonrası objelere erişim
    autoflush=False,
)


# ─── Base Model ──────────────────────────────────────────────────────────────
class Base(DeclarativeBase):
    """Tüm SQLAlchemy ORM modelleri bu class'tan türer."""
    pass


# ─── Dependency Injection için session context manager ───────────────────────
@asynccontextmanager
async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """
    FastAPI ve servisler için async DB session.

    Kullanım (FastAPI route):
        async def my_route(db: AsyncSession = Depends(get_db)):
            ...

    Kullanım (servis içi):
        async with get_db_session() as session:
            await session.execute(...)
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI Depends() için generator wrapper."""
    async with get_db_session() as session:
        yield session


async def check_db_connection() -> bool:
    """Sağlık kontrolü için DB bağlantısını test et."""
    from sqlalchemy import text
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
