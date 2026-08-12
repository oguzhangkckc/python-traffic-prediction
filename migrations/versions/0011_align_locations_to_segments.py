"""Align detector lat/lon to specific TKM segment midpoints

Pulls midpoint coordinates from segment_geometry at apply time so we don't
hardcode possibly-wrong values. coordinates JSONB is [[lat, lon], ...].

Revision ID: 0011
Revises: 0010
Create Date: 2026-05-17
"""

from alembic import op

from src.infrastructure.database.location_alignment import alignment_statements

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # segment_geometry boşsa (taze DB) hepsi no-op olur; geometri senkronu
    # tamamlandığında sync_segment_geometry aynı UPDATE'leri tekrar çalıştırır.
    for stmt in alignment_statements():
        op.execute(stmt)


def downgrade() -> None:
    # 0010'daki değerlere geri dön
    revert = [
        ("D100_KARTAL",          40.9075, 29.1925),
        ("D100_KARTAL_DONUS",    40.9075, 29.1925),
        ("D100_KOZYATAGI",       40.9809, 29.1043),
        ("D100_KOZYATAGI_DONUS", 40.9809, 29.1043),
        ("KUMKAPI",              41.0005, 28.9685),
        ("KUMKAPI_DONUS",        41.0005, 28.9685),
        ("CAGLAYAN",             41.0698, 28.9685),
        ("CAGLAYAN_DONUS",       41.0698, 28.9685),
    ]
    for code, lat, lon in revert:
        op.execute(
            f"UPDATE traffic_locations SET lat = {lat}, lon = {lon} "
            f"WHERE code = '{code}'"
        )
