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

from src.infrastructure.database.location_alignment import bearing_statement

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
    op.execute(bearing_statement())


def downgrade() -> None:
    op.execute("""
        ALTER TABLE traffic_locations
            DROP COLUMN IF EXISTS mapping_updated_at,
            DROP COLUMN IF EXISTS segment_bearing,
            DROP COLUMN IF EXISTS segment_ids
    """)
