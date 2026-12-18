"""Faz 5: model sürümleri (registry) ve canlı tahmin doğruluğu

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-18

  - model_registry init.sql'de tanımlı; burada da guard'lı oluşturulur (migration zinciri tek başına
    şemayı kurabilsin). Lokasyon başına tek aktif sürüm kısmi unique index'le zorlanır.
  - backup_verified_at: sürüm dosyalarının B2'de (models/<KOD>/<sürüm>/) boyut + SHA-1 ile
    doğrulandığı an; NULL olan sürüm sonraki retrain turunda yeniden yüklenir.
  - location_forecast_metrics: dünkü (Europe/Istanbul günü) 1/6/24 sa tahminlerinin gerçekleşen
    tkm_segment ölçümüne karşı MAE'si, model sürümü başına.
"""

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS model_registry (
            id              SERIAL PRIMARY KEY,
            name            VARCHAR(50) NOT NULL,
            version         VARCHAR(50) NOT NULL,
            location_id     INTEGER REFERENCES traffic_locations(id),
            horizon_hours   INTEGER,
            metrics         JSONB,
            artifact_path   VARCHAR(500),
            is_active       BOOLEAN DEFAULT FALSE,
            trained_at      TIMESTAMPTZ DEFAULT NOW(),
            UNIQUE(name, version, location_id, horizon_hours)
        )
    """)
    op.execute("ALTER TABLE model_registry ADD COLUMN IF NOT EXISTS backup_verified_at TIMESTAMPTZ")
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_model_registry_one_active
        ON model_registry (name, location_id) WHERE is_active
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS location_forecast_metrics (
            date          DATE             NOT NULL,
            location_id   INTEGER          NOT NULL REFERENCES traffic_locations(id) ON DELETE CASCADE,
            horizon_hours INTEGER          NOT NULL,
            model_version VARCHAR(50)      NOT NULL,
            n             INTEGER          NOT NULL,
            mae_kmh       DOUBLE PRECISION NOT NULL,
            computed_at   TIMESTAMPTZ      NOT NULL DEFAULT now(),
            CONSTRAINT pk_location_forecast_metrics PRIMARY KEY (date, location_id, horizon_hours, model_version)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS location_forecast_metrics")
    op.execute("DROP INDEX IF EXISTS uq_model_registry_one_active")
    op.execute("ALTER TABLE model_registry DROP COLUMN IF EXISTS backup_verified_at")
