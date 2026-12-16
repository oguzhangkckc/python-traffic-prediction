"""Add calendar_overrides (elle girilen takvim istisnaları)

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-16

holidays paketinin bilmediği köprü/idari izin günleri ya da paketin yanlış tahmin ettiği
bayram günleri için. Tablo boşken sistem tamamen paketle çalışır.
  kind = 'holiday'  → resmi tatil gibi say
         'half_day' → yarım gün (arife gibi)
         'workday'  → paket tatil dese de iş günü say
"""

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS calendar_overrides (
            date       DATE        NOT NULL,
            kind       VARCHAR(20) NOT NULL,
            note       TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT pk_calendar_overrides PRIMARY KEY (date),
            CONSTRAINT ck_calendar_overrides_kind CHECK (kind IN ('holiday', 'half_day', 'workday'))
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS calendar_overrides")
