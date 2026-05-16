"""Add 10 new traffic locations (gidiş + dönüş of 5 detectors) and rename FSM rows

Revision ID: 0008
Revises: 0007
Create Date: 2026-05-16
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


# (code, name, lat, lon, type)
NEW_LOCATIONS = [
    ("FSM_AVRUPA_DONUS",           "FSM Avrupa Girişi - Dönüş",              41.0879, 29.0544, "bridge"),
    ("D100_15TEMMUZ_AVRUPA",       "D100 15 Temmuz Köprüsü Avrupa - Gidiş",  41.0419, 29.0344, "bridge"),
    ("D100_15TEMMUZ_AVRUPA_DONUS", "D100 15 Temmuz Köprüsü Avrupa - Dönüş",  41.0419, 29.0344, "bridge"),
    ("D100_KARTAL",                "D100 Kartal Kavşağı - Gidiş",            40.9100, 29.1908, "highway"),
    ("D100_KARTAL_DONUS",          "D100 Kartal Kavşağı - Dönüş",            40.9100, 29.1908, "highway"),
    ("D100_KOZYATAGI",             "D100 Kozyatağı - Gidiş",                 40.9772, 29.1042, "highway"),
    ("D100_KOZYATAGI_DONUS",       "D100 Kozyatağı - Dönüş",                 40.9772, 29.1042, "highway"),
    ("KUMKAPI",                    "Kumkapı Sahil - Gidiş",                  41.0030, 28.9710, "highway"),
    ("KUMKAPI_DONUS",              "Kumkapı Sahil - Dönüş",                  41.0030, 28.9710, "highway"),
    ("CAGLAYAN",                   "Çağlayan SSK - Gidiş",                   41.0699, 28.9710, "intersection"),
    ("CAGLAYAN_DONUS",             "Çağlayan SSK - Dönüş",                   41.0699, 28.9710, "intersection"),
]


def upgrade() -> None:
    # FSM_AVRUPA mevcut → adını gidiş olarak netleştir
    op.execute(
        "UPDATE traffic_locations SET name = 'FSM Avrupa Girişi - Gidiş' "
        "WHERE code = 'FSM_AVRUPA'"
    )
    # FSM_ANADOLU placeholder (gerçek dedektörü CSV'de yok) → is_active=FALSE,
    # foreign key referansları nedeniyle DELETE yapmıyoruz.
    op.execute("UPDATE traffic_locations SET is_active = FALSE WHERE code = 'FSM_ANADOLU'")

    for code, name, lat, lon, ltype in NEW_LOCATIONS:
        op.execute(
            "INSERT INTO traffic_locations (code, name, lat, lon, type) "
            f"VALUES ('{code}', '{name.replace(chr(39), chr(39)*2)}', {lat}, {lon}, '{ltype}') "
            "ON CONFLICT (code) DO NOTHING"
        )


def downgrade() -> None:
    codes = ",".join(f"'{c}'" for c, *_ in NEW_LOCATIONS)
    op.execute(f"DELETE FROM traffic_locations WHERE code IN ({codes})")
    op.execute(
        "UPDATE traffic_locations SET name = 'FSM Boğaz Köprüsü - Avrupa Girişi' "
        "WHERE code = 'FSM_AVRUPA'"
    )
    op.execute("UPDATE traffic_locations SET is_active = TRUE WHERE code = 'FSM_ANADOLU'")
