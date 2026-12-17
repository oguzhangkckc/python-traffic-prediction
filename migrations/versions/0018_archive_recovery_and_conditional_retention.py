"""segment_traffic native retention'ı kaldır; archive_state.last_attempt_at

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-17

0012'nin koşulsuz 10 günlük retention'ı arşivden bağımsız siliyordu: B2 yüklemesi takıldığında
(2026-08 → 2026-11) arşivlenmemiş saatler kalıcı kayboldu. Yerine enforce_retention_backstop job'u
yalnız verified ya da geçerli yerel kopyası olan saatleri siler (disk acil durumu hariç).

last_attempt_at: failed saatlerin bir sonraki denemesi retry_count'a göre geri çekilir
(1, 2, 4 … saat, üst sınır 24); yeni saatler eski başarısızlar yüzünden beklemez.
"""

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE archive_state ADD COLUMN IF NOT EXISTS last_attempt_at TIMESTAMPTZ")
    op.execute("SELECT remove_retention_policy('segment_traffic', if_exists => TRUE)")


def downgrade() -> None:
    op.execute(
        "SELECT add_retention_policy('segment_traffic', INTERVAL '10 days', if_not_exists => TRUE)"
    )
    op.execute("ALTER TABLE archive_state DROP COLUMN IF EXISTS last_attempt_at")
