"""
TKM Trafik API client.

Endpoints:
  /web/api/TrafficData/v4/SegmentData   — tüm segmentlerin anlık hız/yoğunluk verisi
  /web/api/TrafficData/v1/TunnelSegments — tünel segment ID listesi
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SegmentRecord:
    """Tek bir segment için ham API verisi."""
    segment_id: int
    speed_kmh: float | None
    congestion_class: int | None
    data_type: str | None
    data_time: str | None


@dataclass(slots=True)
class SegmentDataResponse:
    """v4/SegmentData yanıtının parse edilmiş hali."""
    data_date: datetime | None
    records: list[SegmentRecord]
    skipped: int = 0  # parse edilemeyen kayıt sayısı (format değişikliği sinyali)


class SegmentCollector:
    """
    TKM Trafik API'sinden segment verisi çeken async HTTP client.
    Auth gerektirmez; public endpoint.
    """

    _SEGMENT_DATA_PATH = "/web/api/TrafficData/v4/SegmentData"
    _TUNNEL_SEGMENTS_PATH = "/web/api/TrafficData/v1/TunnelSegments"

    def __init__(
        self,
        base_url: str = "https://tkmservices.ibb.gov.tr",
        timeout_seconds: int = 30,
        max_retries: int = 3,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = httpx.Timeout(timeout_seconds)
        self._max_retries = max_retries

    async def fetch_segment_data(self) -> SegmentDataResponse:
        """Tüm segmentlerin anlık hız ve yoğunluk verisini çek."""
        raw = await self._get(self._SEGMENT_DATA_PATH)
        return self._parse_segment_data(raw)

    async def fetch_tunnel_segments(self) -> list[int]:
        """Tünel segment ID listesini çek."""
        raw = await self._get(self._TUNNEL_SEGMENTS_PATH)
        if not isinstance(raw, list):
            raise ValueError(f"Unexpected tunnel segments response type: {type(raw)}")
        return [int(sid) for sid in raw]

    # ── İç metodlar ────────────────────────────────────────────────────────────

    async def _get(self, path: str) -> Any:
        """Retry destekli GET isteği; JSON döner."""
        url = self._base_url + path

        @retry(
            retry=retry_if_exception_type((httpx.TimeoutException, httpx.TransportError)),
            stop=stop_after_attempt(self._max_retries),
            wait=wait_exponential(multiplier=1, min=2, max=10),
            reraise=True,
        )
        async def _do_get() -> Any:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(url)
                response.raise_for_status()
                return response.json()

        try:
            return await _do_get()
        except httpx.HTTPStatusError as e:
            logger.error("TKM API HTTP hata %s: %s", e.response.status_code, url)
            raise
        except Exception as e:
            logger.error("TKM API isteği başarısız (%s): %s", url, e)
            raise

    def _parse_segment_data(self, raw: Any) -> SegmentDataResponse:
        """Ham JSON yanıtını SegmentDataResponse'a dönüştür."""
        if not isinstance(raw, dict):
            raise ValueError(f"Unexpected segment data response type: {type(raw)}")

        data_date: datetime | None = None
        raw_date = raw.get("Date")
        if raw_date:
            try:
                data_date = datetime.fromisoformat(raw_date)
            except ValueError:
                logger.warning("Date alanı parse edilemedi: %s", raw_date)

        records: list[SegmentRecord] = []
        skipped = 0
        for item in raw.get("Data", []):
            try:
                records.append(
                    SegmentRecord(
                        segment_id=int(item["S"]),
                        speed_kmh=float(item["V"]) if item.get("V") is not None else None,
                        congestion_class=int(item["C"]) if item.get("C") is not None else None,
                        data_type=item.get("T"),
                        data_time=item.get("D"),
                    )
                )
            except (KeyError, TypeError, ValueError) as e:
                skipped += 1
                logger.debug("Segment kaydı atlandı (%s): %s", e, item)

        logger.info(
            "SegmentData: %d segment çekildi, %d atlandı (date=%s)", len(records), skipped, data_date
        )
        return SegmentDataResponse(data_date=data_date, records=records, skipped=skipped)
