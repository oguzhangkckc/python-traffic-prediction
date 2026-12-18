"""Faz 3b: kalan 8 lokasyonun eşlemesi + 15 Temmuz düzeltmesi, segment_bearing yeniden hesabı

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-17

Kullanıcı onaylı eşlemeler (Faz 3b aday tablosu):
  - 8 lokasyon ilk kez eşlenir (yalnız segment_ids boşsa; sync_location_segments'in sonraki
    değişikliklerinin üzerine yazmaz).
  - 15 Temmuz: gidiş [10444] → [442, 443], dönüş [444] → [10443, 10442]; yalnız eski değer duruyorsa.
  - segment_bearing tüm eşlemeli lokasyonlar için silinip ilk segmentin yönünden yeniden yazılır.
    Geometri henüz yoksa NULL kalır; worker açılışı / sync_segment_geometry doldurur.
15 Temmuz'un geçmiş ölçümleri migration'da değil, deploy sonrası
src.scripts.recompute_location_history ile yeniden hesaplanır (docs/ops.md).
"""

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

_NEW_MAPPINGS = {
    "CAGLAYAN": [1746],
    "CAGLAYAN_DONUS": [11746],
    "KUMKAPI": [2095],
    "KUMKAPI_DONUS": [12095],
    "D100_KOZYATAGI": [314],
    "D100_KOZYATAGI_DONUS": [10314],
    "D100_KARTAL": [325],
    "D100_KARTAL_DONUS": [10325],
}

# kod: (eski, yeni)
_CHANGED_MAPPINGS = {
    "D100_15TEMMUZ_AVRUPA": ([10444], [442, 443]),
    "D100_15TEMMUZ_AVRUPA_DONUS": ([444], [10443, 10442]),
}

# 0017'deki _BEARING_SQL ile aynı metin: migration'lar uygulama koduna bağlı olmamalı.
_BEARING_SQL = """
        UPDATE traffic_locations t
        SET segment_bearing = b.bearing
        FROM (
            SELECT segment_id,
                   mod((degrees(atan2(
                       sin(radians(lon2 - lon1)) * cos(radians(lat2)),
                       cos(radians(lat1)) * sin(radians(lat2))
                         - sin(radians(lat1)) * cos(radians(lat2)) * cos(radians(lon2 - lon1))
                   )) + 360)::numeric, 360)::real AS bearing
            FROM (
                SELECT segment_id,
                       (coordinates->0->>0)::float AS lat1,
                       (coordinates->0->>1)::float AS lon1,
                       (coordinates->(jsonb_array_length(coordinates) - 1)->>0)::float AS lat2,
                       (coordinates->(jsonb_array_length(coordinates) - 1)->>1)::float AS lon2
                FROM segment_geometry
                WHERE jsonb_array_length(coordinates) >= 2
            ) g
        ) b
        WHERE t.segment_bearing IS NULL
          AND t.segment_ids IS NOT NULL
          AND b.segment_id = t.segment_ids[1]
    """


def _array(ids: list[int]) -> str:
    return "ARRAY[" + ", ".join(str(i) for i in ids) + "]::integer[]"


def _set_mapping(code: str, ids: list[int] | None, where: str) -> str:
    value = _array(ids) if ids is not None else "NULL"
    return (
        f"UPDATE traffic_locations SET segment_ids = {value}, segment_bearing = NULL, "
        f"mapping_updated_at = now() WHERE code = '{code}' AND {where}"
    )


def _recompute_bearings() -> None:
    op.execute("UPDATE traffic_locations SET segment_bearing = NULL WHERE segment_ids IS NOT NULL")
    op.execute(_BEARING_SQL)


def upgrade() -> None:
    for code, ids in _NEW_MAPPINGS.items():
        op.execute(_set_mapping(code, ids, "segment_ids IS NULL"))
    for code, (old, new) in _CHANGED_MAPPINGS.items():
        op.execute(_set_mapping(code, new, f"segment_ids = {_array(old)}"))
    _recompute_bearings()


def downgrade() -> None:
    for code, (old, new) in _CHANGED_MAPPINGS.items():
        op.execute(_set_mapping(code, old, f"segment_ids = {_array(new)}"))
    for code, ids in _NEW_MAPPINGS.items():
        op.execute(_set_mapping(code, None, f"segment_ids = {_array(ids)}"))
    _recompute_bearings()
