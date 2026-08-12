"""Set segment_traffic chunk_time_interval to 1 hour

Revision ID: 0013
Revises: 0012
Create Date: 2026-06-08

Neden: segment_traffic retention'ı 24 saat (ARCHIVE_RETENTION_HOURS), ama chunk
aralığı TimescaleDB varsayılanı olan 7 gündü. 7 günlük bir chunk asla tamamen
"24 saatten eski" olamadığı için drop_chunks onu düşüremiyor, eski satırlar tek
tek DELETE ediliyordu → boş ama index'i şişmiş chunk kabukları birikiyor (15 GB
bloat gözlendi). Chunk aralığını saat bazlı arşiv mimarisine (archive_one_hour)
hizalayıp 1 saate çekiyoruz: her saat tek chunk → arşivle → drop_chunks ile
komple düş. Böylece DELETE yolu devreye girmez, bloat birikmez.

NOT: set_chunk_time_interval yalnızca BUNDAN SONRA oluşacak chunk'ları etkiler;
mevcut 7 günlük chunk'lar kendi hâllerinde yaşlanıp retention ile düşer.
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SELECT set_chunk_time_interval('segment_traffic', INTERVAL '1 hour')")


def downgrade() -> None:
    op.execute("SELECT set_chunk_time_interval('segment_traffic', INTERVAL '7 days')")
