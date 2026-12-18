"""src.scripts.migrate self-heal sırası (DB gerektirmez)."""

from __future__ import annotations

import logging

import pytest

from src.scripts import migrate

NEW_TABLE = "segment_traffic_15m"


class _FakeAlembic:
    """alembic.command yerine geçer; eksik tablo durumunu senaryoya göre günceller.

    resolves_on:
      "upgrade" → bekleyen migration: ilk upgrade tabloyu oluşturur
      "heal"    → alembic_version yanlış revision'da: yalnız stamp base + upgrade düzeltir
      "never"   → hiçbir şey düzeltmez
    """

    def __init__(self, resolves_on: str) -> None:
        self.calls: list[tuple] = []
        self._resolves_on = resolves_on
        self._missing = [NEW_TABLE]
        self._stamped = False

    def upgrade(self, cfg, revision: str) -> None:
        self.calls.append(("upgrade", revision))
        if self._resolves_on == "upgrade" or (self._resolves_on == "heal" and self._stamped):
            self._missing = []

    def stamp(self, cfg, revision: str, purge: bool = False) -> None:
        self.calls.append(("stamp", revision, purge))
        self._stamped = True

    def missing_tables(self) -> list[str]:
        return list(self._missing)


@pytest.fixture
def fake_alembic(monkeypatch):
    def _install(resolves_on: str) -> _FakeAlembic:
        fake = _FakeAlembic(resolves_on)
        monkeypatch.setattr(migrate, "Config", lambda _path: object())
        monkeypatch.setattr(migrate, "command", fake)
        monkeypatch.setattr(migrate, "_missing_tables", fake.missing_tables)
        return fake

    return _install


def test_pending_new_table_migration_does_not_replay_chain(fake_alembic):
    fake = fake_alembic("upgrade")

    assert migrate.main() == 0
    assert fake.calls == [("upgrade", "head")]


def test_stuck_revision_self_heals_with_full_replay(fake_alembic, caplog):
    fake = fake_alembic("heal")

    with caplog.at_level(logging.WARNING, logger=migrate.logger.name):
        assert migrate.main() == 0

    assert fake.calls == [("upgrade", "head"), ("stamp", "base", True), ("upgrade", "head")]
    assert NEW_TABLE in caplog.text


def test_still_missing_after_self_heal_fails(fake_alembic):
    fake = fake_alembic("never")

    assert migrate.main() == 1
    assert fake.calls == [("upgrade", "head"), ("stamp", "base", True), ("upgrade", "head")]


def test_migrations_do_not_import_application_code():
    # Self-heal tüm zinciri baştan koşar; src/ altındaki bir modül değişirse eski migration kırılmasın.
    import ast
    from pathlib import Path

    offenders = []
    for path in sorted(Path("migrations/versions").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else (
                [a.name for a in node.names] if isinstance(node, ast.Import) else [])
            offenders += [f"{path.name}: {n}" for n in names if n == "src" or n.startswith("src.")]
    assert offenders == []
