"""Add unique constraint to segment_traffic (collected_at, segment_id)

Revision ID: 0003
Revises: 0002
Create Date: 2026-04-26

TimescaleDB hypertable'larda ON CONFLICT için unique constraint zorunludur.
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_segment_traffic_pk",
        "segment_traffic",
        ["collected_at", "segment_id"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_segment_traffic_pk", "segment_traffic", type_="unique")
