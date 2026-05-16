"""Relax prediction.horizon_hours CHECK to 1-24 range

Revision ID: 0007
Revises: 0006
Create Date: 2026-05-16
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE predictions DROP CONSTRAINT IF EXISTS predictions_horizon_hours_check")
    op.execute("ALTER TABLE predictions DROP CONSTRAINT IF EXISTS check_horizon")
    op.execute(
        "ALTER TABLE predictions "
        "ADD CONSTRAINT check_horizon CHECK (horizon_hours BETWEEN 1 AND 24)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE predictions DROP CONSTRAINT IF EXISTS check_horizon")
    op.execute(
        "ALTER TABLE predictions "
        "ADD CONSTRAINT check_horizon CHECK (horizon_hours IN (1, 2, 3, 6, 12, 24))"
    )
