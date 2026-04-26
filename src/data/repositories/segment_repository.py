"""
Segment trafik ve tünel segment repository'si.
SegmentTrafficDB ve TunnelSegmentDB üzerinden DB erişimini soyutlar.
"""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import insert

from src.data.collectors.segment_collector import SegmentDataResponse
from src.infrastructure.database.models import SegmentTrafficDB, TunnelSegmentDB

logger = logging.getLogger(__name__)



# asyncpg max 32767 parametre destekler; 7 sütun × 4000 satır = 28000 (güvenli margin)
_CHUNK_SIZE = 4000


class SegmentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save_segment_batch(
        self,
        response: SegmentDataResponse,
        collected_at: datetime,
    ) -> int:
        """
        Bir fetch sonucundaki tüm segment kayıtlarını chunk'lı bulk insert et.
        Aynı (collected_at, segment_id) ikilisi varsa atla (ON CONFLICT DO NOTHING).
        Kaydedilen toplam satır sayısını döndürür.
        """
        if not response.records:
            return 0

        rows = [
            {
                "collected_at": collected_at,
                "segment_id": r.segment_id,
                "data_date": response.data_date,
                "speed_kmh": r.speed_kmh,
                "congestion_class": r.congestion_class,
                "data_type": r.data_type,
                "data_time": r.data_time,
            }
            for r in response.records
        ]

        total_saved = 0
        for i in range(0, len(rows), _CHUNK_SIZE):
            chunk = rows[i : i + _CHUNK_SIZE]
            stmt = (
                insert(SegmentTrafficDB)
                .values(chunk)
                .on_conflict_do_nothing(index_elements=["collected_at", "segment_id"])
            )
            result = await self._session.execute(stmt)
            total_saved += result.rowcount

        logger.info("segment_traffic: %d/%d kayıt eklendi", total_saved, len(rows))
        return total_saved

    async def sync_tunnel_segments(self, segment_ids: list[int]) -> tuple[int, int]:
        """
        Tünel segment ID listesini upsert et.
        Yeni ID'leri ekler; zaten var olanları dokunmaz.
        Döndürür: (yeni_eklenen, toplam_gelen)
        """
        if not segment_ids:
            return 0, 0

        rows = [{"segment_id": sid} for sid in segment_ids]
        stmt = (
            insert(TunnelSegmentDB)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["segment_id"])
        )
        result = await self._session.execute(stmt)
        new_count = result.rowcount
        logger.info(
            "tunnel_segments: %d yeni / %d toplam ID işlendi",
            new_count,
            len(segment_ids),
        )
        return new_count, len(segment_ids)

    async def get_tunnel_segment_ids(self) -> set[int]:
        """DB'deki tüm tünel segment ID'lerini döndürür."""
        result = await self._session.execute(select(TunnelSegmentDB.segment_id))
        return {row[0] for row in result.fetchall()}
