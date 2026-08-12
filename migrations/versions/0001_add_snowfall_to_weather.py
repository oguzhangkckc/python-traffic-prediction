"""Add snowfall column to weather_data

Revision ID: 0001
Revises:
Create Date: 2026-03-06
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # init.sql sıfırdan kurulan DB'de bu kolonu zaten oluşturuyor; migration'lar
    # her deploy'da baştan koşabilsin diye idempotent.
    op.execute("ALTER TABLE weather_data ADD COLUMN IF NOT EXISTS snowfall DOUBLE PRECISION")


def downgrade() -> None:
    op.drop_column("weather_data", "snowfall")
