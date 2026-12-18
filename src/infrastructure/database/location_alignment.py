"""Dedektör lokasyonlarının koordinatlarını TKM segment orta noktalarına hizalar.

sync_segment_geometry job'ı ve worker açılışı kullanır: taze bir DB'de migration
koştuğu anda segment_geometry henüz boş olur (veri TKM API'den sonra gelir), o
yüzden geometri doldurulduktan sonra hizalamanın tekrar çalışması gerekir.
0011 ve 0017 migration'ları bu SQL'lerin yazıldıkları günkü kopyasını taşır; burada
yapılan değişiklik onları etkilemez.
"""

from __future__ import annotations

# (güncellenecek location kodları, referans segment_id)
MAPPINGS: list[tuple[list[str], int]] = [
    (["CAGLAYAN",       "CAGLAYAN_DONUS"],       11746),
    (["KUMKAPI",        "KUMKAPI_DONUS"],         2091),
    (["D100_KOZYATAGI", "D100_KOZYATAGI_DONUS"], 10314),
    (["D100_KARTAL",    "D100_KARTAL_DONUS"],      325),
]


def bearing_statement() -> str:
    """segment_bearing'i boş olan eşlemeli lokasyonlara ilk segmentin yönünü (ilk→son nokta,
    pusula derecesi 0–360) yazar. Geometri henüz yoksa no-op; geometri senkronundan sonra
    tekrar çalışınca dolar."""
    return """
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


def alignment_statements() -> list[str]:
    """coordinates JSONB formatı: [[lat, lon], ...]"""
    statements = []
    for codes, seg_id in MAPPINGS:
        code_list = ",".join(f"'{c}'" for c in codes)
        statements.append(f"""
            UPDATE traffic_locations
            SET lat = m.mid_lat, lon = m.mid_lon
            FROM (
                SELECT
                    AVG((coord->>0)::float) AS mid_lat,
                    AVG((coord->>1)::float) AS mid_lon
                FROM segment_geometry,
                     jsonb_array_elements(coordinates) AS coord
                WHERE segment_id = {seg_id}
            ) m
            WHERE code IN ({code_list})
              AND m.mid_lat IS NOT NULL
              AND m.mid_lon IS NOT NULL
        """)
    return statements
