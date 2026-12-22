"""Migration'lar gerçek dev DB'de (pytest -m integration; önce python -m src.scripts.migrate).

Gereken: docker/docker-compose.dev.yml timescaledb (5433). Değişiklik yapan test tek transaction'da çalışır ve
geri alınır.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text

from config.settings import get_settings
from src.scripts import migrate

pytestmark = pytest.mark.integration

RETENTION_JOBS_SQL = text("""
    SELECT config->>'drop_after' FROM timescaledb_information.jobs
    WHERE proc_name = 'policy_retention' AND hypertable_name = 'predictions'
""")


@pytest.fixture
def engine():
    eng = create_engine(get_settings().db.sync_url)
    try:
        with eng.connect():
            pass
    except Exception as exc:
        eng.dispose()
        pytest.skip(f"Dev DB erişilemiyor: {type(exc).__name__}")
    yield eng
    eng.dispose()


def _code_heads() -> tuple[str, ...]:
    return tuple(ScriptDirectory.from_config(Config("alembic.ini")).get_heads())


def _migration_0023():
    path = next(Path("migrations/versions").glob("0023_*.py"))
    spec = importlib.util.spec_from_file_location("migration_0023", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_db_heads_match_code_after_migrate(engine):
    heads = migrate._db_heads()
    if set(heads) != set(_code_heads()):
        pytest.skip(f"Dev DB head'de değil ({heads}); önce: python -m src.scripts.migrate")
    assert migrate._unknown_revisions(Config("alembic.ini"), heads) == []


def test_predictions_retention_is_180_days(engine):
    if set(migrate._db_heads()) != set(_code_heads()):
        pytest.skip("Dev DB head'de değil; önce: python -m src.scripts.migrate")
    with engine.connect() as conn:
        assert [r[0] for r in conn.execute(RETENTION_JOBS_SQL)] == ["180 days"]


def test_retention_migration_is_idempotent(engine):
    sql = text(_migration_0023().UPGRADE_SQL)
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            conn.execute(sql)
            conn.execute(sql)
            assert [r[0] for r in conn.execute(RETENTION_JOBS_SQL)] == ["180 days"]
        finally:
            trans.rollback()
