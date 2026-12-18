"""Add segment mapping columns to traffic_locations

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-16

Lokasyon → TKM segment eşlemesi koddaki LOCATION_SEGMENT_MAP sözlüğünden DB'ye taşınır.
  segment_ids        : lokasyonu temsil eden segmentler (ilk eleman birincil segment)
  segment_bearing    : birincil segmentin yönü (derece, 0=kuzey); geometri yoksa NULL kalır,
                       sync_segment_geometry sonrası doldurulur
  mapping_updated_at : eşlemenin son değiştiği an
Yalnız bugün bilinen 4 eşleme yazılır; diğer 8 lokasyon Faz 3b'de onaydan sonra eklenecek.
"""

from alembic import op

# location_alignment.bearing_statement()'ın 0017 yazıldığı andaki metni. Migration'lar kendini
# toparlama yolunda baştan koşabildiği için uygulama koduna bağlı olmamalı.
_BEARING_SQL = """
        UPDATE traffic_locations t
        SET segment_bearing = b.bearing
        FROM (
            SELECT segment_id,
                   mod((degrees(atan2(
                       sin(radians(lon2 - lon1)) * cos(radians(lat2)),
                       cos(radians(lat1)) * sin(radians(lat2))
                         - sin(radians(lat1)) * cos(radians(lat2)) * cos(radians(lon2 - lon1))
                   )) + 360)::numeric, 360)::real AS bearing
            FROM (
                SELECT segment_id,
                       (coordinates->0->>0)::float AS lat1,
                       (coordinates->0->>1)::float AS lon1,
                       (coordinates->(jsonb_array_length(coordinates) - 1)->>0)::float AS lat2,
                       (coordinates->(jsonb_array_length(coordinates) - 1)->>1)::float AS lon2
                FROM segment_geometry
                WHERE jsonb_array_length(coordinates) >= 2
            ) g
        ) b
        WHERE t.segment_bearing IS NULL
          AND t.segment_ids IS NOT NULL
          AND b.segment_id = t.segment_ids[1]
    """

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

_KNOWN_MAPPINGS = {
    "FSM_AVRUPA": 472,
    "FSM_AVRUPA_DONUS": 10472,
    "D100_15TEMMUZ_AVRUPA": 10444,
    "D100_15TEMMUZ_AVRUPA_DONUS": 444,
}


def upgrade() -> None:
    op.execute("""
        ALTER TABLE traffic_locations
            ADD COLUMN IF NOT EXISTS segment_ids        INTEGER[],
            ADD COLUMN IF NOT EXISTS segment_bearing    REAL,
            ADD COLUMN IF NOT EXISTS mapping_updated_at TIMESTAMPTZ
    """)
    for code, segment_id in _KNOWN_MAPPINGS.items():
        op.execute(
            f"UPDATE traffic_locations SET segment_ids = ARRAY[{segment_id}], "
            f"mapping_updated_at = now() "
            f"WHERE code = '{code}' AND segment_ids IS NULL"
        )
    op.execute(_BEARING_SQL)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE traffic_locations
            DROP COLUMN IF EXISTS mapping_updated_at,
            DROP COLUMN IF EXISTS segment_bearing,
            DROP COLUMN IF EXISTS segment_ids
    """)
