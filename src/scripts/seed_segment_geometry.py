"""
TKM API /v3/Segments/{page} endpoint'inden tüm segment geometrilerini çekip
segment_geometry tablosuna kaydeder.

Çalıştırma:
  python -m src.scripts.seed_segment_geometry
"""

import asyncio
import json
import logging
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.infrastructure.database.connection import AsyncSessionLocal
from src.infrastructure.database.models import SegmentGeometryDB

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

BASE_URL = "https://tkmservices.ibb.gov.tr/web/api/TrafficData/v3/Segments"
CHUNK_SIZE = 500


async def fetch_page(client: httpx.AsyncClient, page: int) -> list[dict]:
    resp = await client.get(f"{BASE_URL}/{page}", timeout=30)
    resp.raise_for_status()
    return resp.json()


async def seed():
    total_inserted = 0
    total_skipped = 0

    async with httpx.AsyncClient() as client:
        page = 0
        while True:
            logger.info("Sayfa %d çekiliyor…", page)
            data = await fetch_page(client, page)

            if not data:
                logger.info("Sayfa %d boş — tamamlandı.", page)
                break

            rows = []
            for item in data:
                try:
                    coords = json.loads(item["G"])
                    rows.append({
                        "segment_id": int(item["S"]),
                        "coordinates": coords,
                        "district": item.get("Z"),
                    })
                except (KeyError, json.JSONDecodeError, ValueError) as e:
                    logger.debug("Segment atlandı: %s — %s", item.get("S"), e)

            # Chunk'lı bulk upsert
            async with AsyncSessionLocal() as session:
                for i in range(0, len(rows), CHUNK_SIZE):
                    chunk = rows[i:i + CHUNK_SIZE]
                    stmt = (
                        pg_insert(SegmentGeometryDB)
                        .values(chunk)
                        .on_conflict_do_update(
                            index_elements=["segment_id"],
                            set_={"coordinates": pg_insert(SegmentGeometryDB).excluded.coordinates,
                                  "district": pg_insert(SegmentGeometryDB).excluded.district},
                        )
                    )
                    result = await session.execute(stmt)
                    total_inserted += result.rowcount
                await session.commit()

            logger.info("Sayfa %d: %d segment işlendi", page, len(rows))
            page += 1

    logger.info("Tamamlandı — toplam %d satır eklendi/güncellendi", total_inserted)


if __name__ == "__main__":
    asyncio.run(seed())
