"""Refine lat/lon for detector locations so map markers fall on roads, not buildings

Revision ID: 0010
Revises: 0009
Create Date: 2026-05-17
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


# (code, new_lat, new_lon, old_lat, old_lon)
UPDATES = [
    ("D100_KARTAL",          40.9075, 29.1925, 40.9100, 29.1908),
    ("D100_KARTAL_DONUS",    40.9075, 29.1925, 40.9100, 29.1908),
    ("D100_KOZYATAGI",       40.9809, 29.1043, 40.9772, 29.1042),
    ("D100_KOZYATAGI_DONUS", 40.9809, 29.1043, 40.9772, 29.1042),
    ("KUMKAPI",              41.0005, 28.9685, 41.0030, 28.9710),
    ("KUMKAPI_DONUS",        41.0005, 28.9685, 41.0030, 28.9710),
    ("CAGLAYAN",             41.0698, 28.9685, 41.0699, 28.9710),
    ("CAGLAYAN_DONUS",       41.0698, 28.9685, 41.0699, 28.9710),
]


def upgrade() -> None:
    for code, lat, lon, *_ in UPDATES:
        op.execute(
            f"UPDATE traffic_locations SET lat = {lat}, lon = {lon} "
            f"WHERE code = '{code}'"
        )


def downgrade() -> None:
    for code, _, _, old_lat, old_lon in UPDATES:
        op.execute(
            f"UPDATE traffic_locations SET lat = {old_lat}, lon = {old_lon} "
            f"WHERE code = '{code}'"
        )
