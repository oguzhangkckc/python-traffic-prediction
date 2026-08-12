"""Add indexes on segment_traffic for live endpoint performance

Revision ID: 0005
Revises: 0004
Create Date: 2026-04-29
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # MAX(collected_at) sorgusunu hızlandırır
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_segment_traffic_collected_at
            ON segment_traffic (collected_at DESC)
    """)
    # JOIN: collected_at + segment_id
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_segment_traffic_join
            ON segment_traffic (collected_at, segment_id)
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_segment_traffic_join")
    op.execute("DROP INDEX IF EXISTS idx_segment_traffic_collected_at")
