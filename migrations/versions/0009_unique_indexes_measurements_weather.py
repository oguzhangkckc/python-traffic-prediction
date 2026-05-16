"""Dedupe + add UNIQUE indexes on traffic_measurements & weather_data

Hypertable UNIQUE constraints MUST include the partitioning column (time).
ctid alone is not globally unique across hypertable chunks, so we identify
rows by (tableoid, ctid).

Revision ID: 0009
Revises: 0008
Create Date: 2026-05-17
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ─── traffic_measurements: dedupe by (time, location_id) ────────────────
    op.execute("""
        DELETE FROM traffic_measurements t
        WHERE (t.tableoid::regclass::text || '|' || t.ctid::text) IN (
            SELECT tableoid::regclass::text || '|' || ctid::text
            FROM (
                SELECT tableoid, ctid,
                       ROW_NUMBER() OVER (PARTITION BY time, location_id ORDER BY ctid) AS rn
                FROM traffic_measurements
            ) x
            WHERE rn > 1
        );
    """)
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_traffic_measurements_time_loc
            ON traffic_measurements (time, location_id);
    """)

    # ─── weather_data: dedupe by (time, location_id, is_forecast) ───────────
    # forecast satırlarında en yeni fetched_at'i tut (cron sürekli üzerine yazıyor)
    op.execute("""
        DELETE FROM weather_data w
        WHERE (w.tableoid::regclass::text || '|' || w.ctid::text) IN (
            SELECT tableoid::regclass::text || '|' || ctid::text
            FROM (
                SELECT tableoid, ctid,
                       ROW_NUMBER() OVER (
                           PARTITION BY time, location_id, is_forecast
                           ORDER BY fetched_at DESC NULLS LAST, ctid DESC
                       ) AS rn
                FROM weather_data
            ) x
            WHERE rn > 1
        );
    """)
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_weather_data_time_loc_forecast
            ON weather_data (time, location_id, is_forecast);
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_weather_data_time_loc_forecast")
    op.execute("DROP INDEX IF EXISTS uq_traffic_measurements_time_loc")
