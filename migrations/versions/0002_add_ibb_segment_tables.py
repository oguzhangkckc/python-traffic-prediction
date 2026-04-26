"""Add live segment traffic and tunnel segment tables

Revision ID: 0002
Revises: 0001
Create Date: 2026-04-26
"""

from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ── segment_traffic ────────────────────────────────────────────────────────
    op.create_table(
        "segment_traffic",
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("segment_id", sa.Integer(), nullable=False),
        sa.Column("data_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("speed_kmh", sa.Float(), nullable=True),
        sa.Column("congestion_class", sa.SmallInteger(), nullable=True),
        sa.Column("data_type", sa.String(10), nullable=True),
        sa.Column("data_time", sa.String(10), nullable=True),
        sa.UniqueConstraint("collected_at", "segment_id", name="uq_segment_traffic_pk"),
    )

    # TimescaleDB hypertable — collected_at ekseni üzerinde
    op.execute(
        "SELECT create_hypertable('segment_traffic', 'collected_at', if_not_exists => TRUE)"
    )

    op.create_index(
        "idx_segment_traffic_segment_time",
        "segment_traffic",
        ["segment_id", sa.text("collected_at DESC")],
    )

    # ── tunnel_segments ────────────────────────────────────────────────────────
    op.create_table(
        "tunnel_segments",
        sa.Column("segment_id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column(
            "first_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("tunnel_segments")
    op.drop_index("idx_segment_traffic_segment_time", table_name="segment_traffic")
    op.drop_table("segment_traffic")
