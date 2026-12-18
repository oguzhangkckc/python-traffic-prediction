"""Faz 5b: günlük tahmin doğruluğunda model türü

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-18

  - location_forecast_metrics.model_name: tahmini üreten modelin adı (predictions.model_name; lightgbm ya
    da profile). PK değişmez; bir sürüm tek türdür. Eski satırlarda NULL kalır, job son 7 günü her gün
    yeniden yazdığı için kısa sürede dolar.
"""

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE location_forecast_metrics ADD COLUMN IF NOT EXISTS model_name VARCHAR(50)")


def downgrade() -> None:
    op.execute("ALTER TABLE location_forecast_metrics DROP COLUMN IF EXISTS model_name")
