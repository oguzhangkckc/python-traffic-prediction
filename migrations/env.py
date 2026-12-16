import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

# Pydantic Settings ve SQLAlchemy Base objesini import ediyoruz
from config.settings import get_settings
from src.infrastructure.database.connection import Base
# Tüm tabloların oluşması için modellerin buraya import edilmesi ŞART:
from src.infrastructure.database import models  # noqa

# ─── Alembic Config ────────────────────────────────────────────────────────────
config = context.config

if config.config_file_name is not None:
    # src.scripts.migrate alembic'i süreç içinden çağırır; varsayılan True onun
    # logger'ını kapatıp self-heal uyarısını deploy loglarından siler.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Model metadata (Alembic hangi tabloları yönetecek?)
target_metadata = Base.metadata

# Veritabanı URL'sini pydantic ayarlarından çek:
settings = get_settings()
config.set_main_option("sqlalchemy.url", settings.db.url)


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.
    This configures the context with just a URL and not an Engine,
    though an Engine is acceptable here as well. By skipping the Engine creation
    we don't even need a DBAPI to be available.
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """In this scenario we need to create an Engine and associate a connection with the context."""
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
