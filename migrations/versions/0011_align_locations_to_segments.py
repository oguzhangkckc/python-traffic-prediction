"""Align detector lat/lon to specific TKM segment midpoints

Pulls midpoint coordinates from segment_geometry at apply time so we don't
hardcode possibly-wrong values. coordinates JSONB is [[lat, lon], ...].

Revision ID: 0011
Revises: 0010
Create Date: 2026-05-17
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


# (location_codes_to_update, segment_id_reference)
MAPPINGS = [
    (["CAGLAYAN",       "CAGLAYAN_DONUS"],       11746),
    (["KUMKAPI",        "KUMKAPI_DONUS"],         2091),
    (["D100_KOZYATAGI", "D100_KOZYATAGI_DONUS"], 10314),
    (["D100_KARTAL",    "D100_KARTAL_DONUS"],      325),
]


def upgrade() -> None:
    for codes, seg_id in MAPPINGS:
        code_list = ",".join(f"'{c}'" for c in codes)
        op.execute(f"""
            UPDATE traffic_locations
            SET lat = m.mid_lat, lon = m.mid_lon
            FROM (
                SELECT
                    AVG((coord->>0)::float) AS mid_lat,
                    AVG((coord->>1)::float) AS mid_lon
                FROM segment_geometry,
                     jsonb_array_elements(coordinates) AS coord
                WHERE segment_id = {seg_id}
            ) m
            WHERE code IN ({code_list})
              AND m.mid_lat IS NOT NULL
              AND m.mid_lon IS NOT NULL
        """)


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
