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
    op.create_index(
        "idx_segment_traffic_collected_at",
        "segment_traffic",
        ["collected_at"],
        postgresql_ops={"collected_at": "DESC"},
    )
    # JOIN: collected_at + segment_id
    op.create_index(
        "idx_segment_traffic_join",
        "segment_traffic",
        ["collected_at", "segment_id"],
    )


def downgrade() -> None:
    op.drop_index("idx_segment_traffic_join", table_name="segment_traffic")
    op.drop_index("idx_segment_traffic_collected_at", table_name="segment_traffic")
