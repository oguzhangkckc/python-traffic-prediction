"""Add segment_geometry table

Revision ID: 0004
Revises: 0003
Create Date: 2026-04-26
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS segment_geometry (
            segment_id  INTEGER PRIMARY KEY,
            coordinates JSONB NOT NULL,          -- [[lat, lon], ...]
            district    VARCHAR(100),
            fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS segment_geometry")
