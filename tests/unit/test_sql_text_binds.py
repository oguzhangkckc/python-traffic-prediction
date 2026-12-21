"""text() SQL'inde ':ad::tip' yazımı yasak: SQLAlchemy ardından ':' gelen adı bind saymaz, sorgu Postgres'e ham
':ad' ile gider. cleanup.drop_chunks_before bu yüzden 2026-05-23'ten 2026-12-21'e kadar her saat sözdizimi hatası
verdi ve chunk'lar birikti. Tür dönüşümü CAST(:ad AS tip) ile yazılır."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[2]
SCANNED = ("src", "migrations", "config")
# SQLAlchemy'nin bind kalıbı (?<![:\w\\]):(\w+)(?!:) ile aynı başlangıç, ama ardından ':' → bind değil
FORBIDDEN = re.compile(r"(?<![:\w\\]):[A-Za-z_]\w*::")


def _string_constants(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value


def test_bind_followed_by_cast_is_not_bound_by_sqlalchemy():
    assert text("SELECT drop_chunks(:table::regclass)").compile().params == {}
    assert set(text("SELECT drop_chunks(CAST(:table AS regclass))").compile().params) == {"table"}


@pytest.mark.parametrize("sql,forbidden", [
    ("SELECT drop_chunks(:table::regclass, older_than => :older_than)", True),
    ("WHERE x = :v::int", True),
    ("SELECT drop_chunks(CAST(:table AS regclass), older_than => CAST(:older_than AS timestamptz))", False),
    ("SELECT tableoid::regclass::text, now()::date", False),
    ("SELECT '12:30'::time, :at", False),
])
def test_forbidden_pattern(sql, forbidden):
    assert bool(FORBIDDEN.search(sql)) is forbidden


def test_no_string_in_application_code_uses_bind_followed_by_cast():
    hits = [
        f"{path.relative_to(ROOT)}:{line}: {match.group(0)}"
        for folder in SCANNED
        for path in sorted((ROOT / folder).rglob("*.py"))
        for line, value in _string_constants(path)
        for match in [FORBIDDEN.search(value)]
        if match
    ]
    assert hits == [], "CAST(:ad AS tip) kullan: " + "; ".join(hits)
