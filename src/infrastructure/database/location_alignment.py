"""Dedektör lokasyonlarının koordinatlarını TKM segment orta noktalarına hizalar.

Hem 0011 migration'ı hem de sync_segment_geometry job'ı bunu kullanır: taze bir
DB'de migration koştuğu anda segment_geometry henüz boş olur (veri TKM API'den
sonra gelir), o yüzden geometri doldurulduktan sonra hizalamanın tekrar
çalışması gerekir.
"""

from __future__ import annotations

# (güncellenecek location kodları, referans segment_id)
MAPPINGS: list[tuple[list[str], int]] = [
    (["CAGLAYAN",       "CAGLAYAN_DONUS"],       11746),
    (["KUMKAPI",        "KUMKAPI_DONUS"],         2091),
    (["D100_KOZYATAGI", "D100_KOZYATAGI_DONUS"], 10314),
    (["D100_KARTAL",    "D100_KARTAL_DONUS"],      325),
]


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
