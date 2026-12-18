"""Align detector lat/lon to specific TKM segment midpoints

Pulls midpoint coordinates from segment_geometry at apply time so we don't
hardcode possibly-wrong values. coordinates JSONB is [[lat, lon], ...].

Revision ID: 0011
Revises: 0010
Create Date: 2026-05-17
"""

from alembic import op

# location_alignment.alignment_statements()'ın 0011 yazıldığı andaki çıktısı (bkz. 0017'deki not).
_ALIGNMENT_SQL = [
    """
            UPDATE traffic_locations
            SET lat = m.mid_lat, lon = m.mid_lon
            FROM (
                SELECT
                    AVG((coord->>0)::float) AS mid_lat,
                    AVG((coord->>1)::float) AS mid_lon
                FROM segment_geometry,
                     jsonb_array_elements(coordinates) AS coord
                WHERE segment_id = 11746
            ) m
            WHERE code IN ('CAGLAYAN','CAGLAYAN_DONUS')
              AND m.mid_lat IS NOT NULL
              AND m.mid_lon IS NOT NULL
        """,
    """
            UPDATE traffic_locations
            SET lat = m.mid_lat, lon = m.mid_lon
            FROM (
                SELECT
                    AVG((coord->>0)::float) AS mid_lat,
                    AVG((coord->>1)::float) AS mid_lon
                FROM segment_geometry,
                     jsonb_array_elements(coordinates) AS coord
                WHERE segment_id = 2091
            ) m
            WHERE code IN ('KUMKAPI','KUMKAPI_DONUS')
              AND m.mid_lat IS NOT NULL
              AND m.mid_lon IS NOT NULL
        """,
    """
            UPDATE traffic_locations
            SET lat = m.mid_lat, lon = m.mid_lon
            FROM (
                SELECT
                    AVG((coord->>0)::float) AS mid_lat,
                    AVG((coord->>1)::float) AS mid_lon
                FROM segment_geometry,
                     jsonb_array_elements(coordinates) AS coord
                WHERE segment_id = 10314
            ) m
            WHERE code IN ('D100_KOZYATAGI','D100_KOZYATAGI_DONUS')
              AND m.mid_lat IS NOT NULL
              AND m.mid_lon IS NOT NULL
        """,
    """
            UPDATE traffic_locations
            SET lat = m.mid_lat, lon = m.mid_lon
            FROM (
                SELECT
                    AVG((coord->>0)::float) AS mid_lat,
                    AVG((coord->>1)::float) AS mid_lon
                FROM segment_geometry,
                     jsonb_array_elements(coordinates) AS coord
                WHERE segment_id = 325
            ) m
            WHERE code IN ('D100_KARTAL','D100_KARTAL_DONUS')
              AND m.mid_lat IS NOT NULL
              AND m.mid_lon IS NOT NULL
        """,
]

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # segment_geometry boşsa (taze DB) hepsi no-op olur; geometri senkronu
    # tamamlandığında sync_segment_geometry aynı UPDATE'leri tekrar çalıştırır.
    for stmt in _ALIGNMENT_SQL:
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
