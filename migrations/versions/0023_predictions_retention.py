"""predictions hypertable'ına 180 günlük retention

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-22

predictions'ta retention yoktu (Pi'de 757 MB, her saat 12 lokasyon × 6 ufuk büyüyor). Okuyanların en uzun penceresi
8 gün: compute_forecast_metrics son 7 yerel günü yazar (created_at ≥ pencere − 25 sa), Kartal/Kumkapı takas
kontrolü 7 gün, /comparison 24 saat. Doğruluk geçmişi location_forecast_metrics'te kalır (retention yok).
Hypertable created_at'e göre bölümlü: politika created_at'i 180 günden eski chunk'ları düşürür (TimescaleDB job'u,
günde bir). predictions hypertable değilse (init.sql'siz kurulum) dokunulmaz.
"""

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


_IF_HYPERTABLE = """
    DO $$
    BEGIN
        IF EXISTS (
            SELECT 1 FROM timescaledb_information.hypertables WHERE hypertable_name = 'predictions'
        ) THEN
            PERFORM {call};
        END IF;
    END $$
"""
UPGRADE_SQL = _IF_HYPERTABLE.format(call="add_retention_policy('predictions', INTERVAL '180 days', if_not_exists => TRUE)")
DOWNGRADE_SQL = _IF_HYPERTABLE.format(call="remove_retention_policy('predictions', if_exists => TRUE)")


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
