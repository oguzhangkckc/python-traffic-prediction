"""Add archive_state table for B2 archiving pipeline

Revision ID: 0006
Revises: 0005
Create Date: 2026-05-02
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS archive_state (
            table_name      VARCHAR(50) NOT NULL,
            hour_bucket     TIMESTAMPTZ NOT NULL,
            -- pending → exported → uploaded → verified → cleaned (or failed at any step)
            status          VARCHAR(20) NOT NULL DEFAULT 'pending',
            row_count       BIGINT,
            file_size_bytes BIGINT,
            sha256          VARCHAR(64),
            b2_path         TEXT,
            exported_at     TIMESTAMPTZ,
            uploaded_at     TIMESTAMPTZ,
            verified_at     TIMESTAMPTZ,
            cleaned_at      TIMESTAMPTZ,
            error           TEXT,
            retry_count     SMALLINT NOT NULL DEFAULT 0,
            CONSTRAINT pk_archive_state PRIMARY KEY (table_name, hour_bucket)
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_archive_state_status
            ON archive_state (table_name, status, hour_bucket)
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_archive_state_status")
    op.execute("DROP TABLE IF EXISTS archive_state")
