"""Drop redundant idx_segment_traffic_join index

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-24

Neden: idx_segment_traffic_join (collected_at, segment_id) ile 0003'teki
uq_segment_traffic_pk UNIQUE (collected_at, segment_id) ayni kolonlari ayni
sirayla kapsiyor; join index'in kullanabildigi her sorguyu unique index de
karsilar. Kopya index her saatlik chunk'ta ~23 MB tutuyor (10 gunde ~5 GB) ve
her insert'te ayrica guncelleniyordu.

Prod'da 2026-11-24'te elle uygulandi; IF EXISTS sayesinde migration tekrar
calistiginda bir sey yapmaz.
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_segment_traffic_join")


def downgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_segment_traffic_join "
        "ON segment_traffic (collected_at, segment_id)"
    )
