"""Add archive_state table for B2 archiving pipeline

Revision ID: 0006
Revises: 0005
Create Date: 2026-05-02
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "archive_state",
        sa.Column("table_name", sa.String(50), nullable=False),
        sa.Column("hour_bucket", sa.DateTime(timezone=True), nullable=False),
        # pending → exported → uploaded → verified → cleaned  (or failed at any step)
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("row_count", sa.BigInteger(), nullable=True),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("sha256", sa.String(64), nullable=True),
        sa.Column("b2_path", sa.Text(), nullable=True),
        sa.Column("exported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cleaned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("retry_count", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("table_name", "hour_bucket", name="pk_archive_state"),
    )
    op.create_index(
        "idx_archive_state_status",
        "archive_state",
        ["table_name", "status", "hour_bucket"],
    )


def downgrade() -> None:
    op.drop_index("idx_archive_state_status", table_name="archive_state")
    op.drop_table("archive_state")
