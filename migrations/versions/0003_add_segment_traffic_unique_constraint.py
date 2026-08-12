"""Add unique constraint to segment_traffic (collected_at, segment_id)

Revision ID: 0003
Revises: 0002
Create Date: 2026-04-26

TimescaleDB hypertable'larda ON CONFLICT için unique constraint zorunludur.
ADD CONSTRAINT'in IF NOT EXISTS'i yok → pg_constraint kontrolüyle idempotent yapıldı.
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'uq_segment_traffic_pk'
            ) THEN
                ALTER TABLE segment_traffic
                    ADD CONSTRAINT uq_segment_traffic_pk UNIQUE (collected_at, segment_id);
            END IF;
        END $$;
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE segment_traffic DROP CONSTRAINT IF EXISTS uq_segment_traffic_pk")
