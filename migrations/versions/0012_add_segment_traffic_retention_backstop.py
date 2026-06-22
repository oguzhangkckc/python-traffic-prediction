"""segment_traffic native retention backstop (savunma katmanı 2)

Asıl silme app-seviyesinde (archive → B2 → verify → drop_chunks @24h) yapılır.
Bu native policy, B2'den bağımsız bir güvenlik tavanıdır: 10 günden eski chunk'lar
arşiv bozuk olsa bile koşulsuz düşürülür → disk asla dolmaz.

Revision ID: 0012
Revises: 0011
"""
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "SELECT add_retention_policy('segment_traffic', INTERVAL '10 days', "
        "if_not_exists => TRUE)"
    )


def downgrade() -> None:
    op.execute(
        "SELECT remove_retention_policy('segment_traffic', if_exists => TRUE)"
    )
