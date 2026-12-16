"""Add segment_traffic_15m (15 dk segment özetleri) and segment_forecast_metrics

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-16

segment_traffic_15m: segment_traffic ham verisinin (≈1 dk) 15 dakikalık medyan özeti.
  - Canlı tahmin paneli bu tablodan okunur (ham tablo 24 saatte arşivlenip silindiği için
    haftalık lag özellikleri ham tablodan hesaplanamaz).
  - Arşivden üretilen bin parquet'leriyle birebir aynı toplama mantığı
    (src/segment_forecast/ingest.py).
  - 21 gün retention (~12K segment × 96 bin × 21 gün ≈ 24M satır), 1 günlük chunk.

segment_forecast_metrics: canlı tahminlerin gerçekleşen değerlere göre saatlik doğruluğu.
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS segment_traffic_15m (
            bin_start        TIMESTAMPTZ NOT NULL,
            segment_id       INTEGER     NOT NULL,
            speed_kmh        REAL,
            speed_mean       REAL,
            congestion_class SMALLINT,
            n_obs            SMALLINT,
            CONSTRAINT pk_segment_traffic_15m PRIMARY KEY (bin_start, segment_id)
        )
    """)
    op.execute("""
        SELECT create_hypertable('segment_traffic_15m', 'bin_start',
                                 chunk_time_interval => INTERVAL '1 day',
                                 if_not_exists => TRUE, migrate_data => TRUE)
    """)
    op.execute("""
        SELECT add_retention_policy('segment_traffic_15m', INTERVAL '21 days', if_not_exists => TRUE)
    """)

    op.execute("""
        CREATE TABLE IF NOT EXISTS segment_forecast_metrics (
            target_bin          TIMESTAMPTZ NOT NULL,
            horizon_min         INTEGER     NOT NULL,
            model_version       VARCHAR(50),
            n                   INTEGER     NOT NULL,
            mae_kmh             REAL,
            rmse_kmh            REAL,
            class_acc           REAL,
            class_within1       REAL,
            jam_precision       REAL,
            jam_recall          REAL,
            persistence_mae_kmh REAL,
            evaluated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT pk_segment_forecast_metrics PRIMARY KEY (target_bin, horizon_min)
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_segment_forecast_metrics_h
            ON segment_forecast_metrics (horizon_min, target_bin DESC)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS segment_forecast_metrics")
    op.execute("SELECT remove_retention_policy('segment_traffic_15m', if_exists => TRUE)")
    op.execute("DROP TABLE IF EXISTS segment_traffic_15m")
