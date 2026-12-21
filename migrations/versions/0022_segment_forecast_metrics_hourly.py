"""Faz 6a: segment_forecast_metrics saat × ufuk toplu satır, sunulan tahminci ve yoğun dilim

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-21

  - evaluate_segment_forecasts artık ufuk başına saatte tek satır yazar (target_bin = saatin başı, o
    saatin 4 hedef bin'i birleşik). Segment başına satır yok; ~192 satır/gün, 90 gün tutulur (job siler).
  - served: o ufukta sunulan tahminci (model | persistence | profile; artefakt meta.serving).
  - macro_f1: 4 TKM sınıfının F1 ortalaması. jam_n / jam_mae_kmh / persistence_jam_mae_kmh: gerçek sınıfı
    ≥ 3 (yoğun) olan örnekler; genel MAE serbest akışın ağırlığıyla iyi görünür.
  Var olan satırlara dokunulmaz (prod'da evaluate henüz çalışmadı, tablo boş).
"""

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("served", "VARCHAR(16)"),
    ("macro_f1", "REAL"),
    ("jam_n", "INTEGER"),
    ("jam_mae_kmh", "REAL"),
    ("persistence_jam_mae_kmh", "REAL"),
)


def upgrade() -> None:
    for name, kind in _COLUMNS:
        op.execute(f"ALTER TABLE segment_forecast_metrics ADD COLUMN IF NOT EXISTS {name} {kind}")


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.execute(f"ALTER TABLE segment_forecast_metrics DROP COLUMN IF EXISTS {name}")
