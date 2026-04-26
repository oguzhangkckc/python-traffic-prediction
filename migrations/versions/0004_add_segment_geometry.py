"""Add segment_geometry table

Revision ID: 0004
Revises: 0003
Create Date: 2026-04-26
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "segment_geometry",
        sa.Column("segment_id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("coordinates", JSONB(), nullable=False),   # [[lat,lon], ...]
        sa.Column("district", sa.String(100), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("segment_geometry")
