"""Add live segment traffic and tunnel segment tables

Revision ID: 0002
Revises: 0001
Create Date: 2026-04-26

Not: Tüm DDL idempotent — init.sql ile kurulmuş bir DB üzerinde de sorunsuz koşar.
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS segment_traffic (
            collected_at     TIMESTAMPTZ NOT NULL,
            segment_id       INTEGER NOT NULL,
            data_date        TIMESTAMPTZ,
            speed_kmh        DOUBLE PRECISION,
            congestion_class SMALLINT,
            data_type        VARCHAR(10),
            data_time        VARCHAR(10)
        )
    """)
    op.execute(
        "SELECT create_hypertable('segment_traffic', 'collected_at', "
        "chunk_time_interval => INTERVAL '1 hour', if_not_exists => TRUE)"
    )
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_segment_traffic_segment_time
            ON segment_traffic (segment_id, collected_at DESC)
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS tunnel_segments (
            segment_id    INTEGER PRIMARY KEY,
            first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS tunnel_segments")
    op.execute("DROP INDEX IF EXISTS idx_segment_traffic_segment_time")
    op.execute("DROP TABLE IF EXISTS segment_traffic")
