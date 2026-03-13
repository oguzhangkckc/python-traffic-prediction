"""Add snowfall column to weather_data

Revision ID: 0001
Revises:
Create Date: 2026-03-06
"""

from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("weather_data", sa.Column("snowfall", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("weather_data", "snowfall")
