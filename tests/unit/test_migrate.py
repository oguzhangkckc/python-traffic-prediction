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
        monkeypatch.setattr(migrate, "_db_heads", lambda: ("0022",))
        monkeypatch.setattr(migrate, "_unknown_revisions", lambda cfg, heads: [])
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


# ── DB koddan ileride (Faz 7.6: önceki imaja geri dönüş) ─────────────────────

def test_known_revisions_come_from_this_images_migrations():
    from alembic.config import Config

    cfg = Config("alembic.ini")
    assert migrate._unknown_revisions(cfg, ("0022",)) == []
    assert migrate._unknown_revisions(cfg, ()) == []
    # Kısmi kimlik eşleşmesi yok: "002" bilinen bir revision değildir
    assert migrate._unknown_revisions(cfg, ("0999", "002")) == ["002", "0999"]


def test_db_ahead_of_code_warns_and_exits_zero_without_touching_schema(fake_alembic, monkeypatch, caplog):
    fake = fake_alembic("never")
    monkeypatch.setattr(migrate, "_db_heads", lambda: ("0999",))
    monkeypatch.setattr(migrate, "_unknown_revisions", lambda cfg, heads: ["0999"])
    monkeypatch.setattr(migrate, "_code_head", lambda cfg: "0023")

    with caplog.at_level(logging.WARNING, logger=migrate.logger.name):
        assert migrate.main() == 0

    assert fake.calls == []  # ne upgrade, ne stamp base (self-heal alembic_version'ı geri çekerdi)
    assert "0999" in caplog.text and "geri ALINMIYOR" in caplog.text


def test_cant_locate_revision_during_upgrade_is_treated_as_db_ahead(fake_alembic, monkeypatch, caplog):
    from alembic.util import CommandError

    fake = fake_alembic("never")
    monkeypatch.setattr(migrate, "_code_head", lambda cfg: "0023")

    def upgrade(cfg, revision):
        fake.calls.append(("upgrade", revision))
        raise CommandError("Can't locate revision identified by '0999'")

    fake.upgrade = upgrade
    with caplog.at_level(logging.WARNING, logger=migrate.logger.name):
        assert migrate.main() == 0
    assert fake.calls == [("upgrade", "head")]
    assert "0999" in caplog.text


def test_other_upgrade_errors_still_fail(fake_alembic):
    from alembic.util import CommandError

    fake = fake_alembic("never")

    def upgrade(cfg, revision):
        raise CommandError("Multiple head revisions are present")

    fake.upgrade = upgrade
    with pytest.raises(CommandError):
        migrate.main()
