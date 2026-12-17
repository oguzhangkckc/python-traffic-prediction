"""Eşlemeli lokasyonların eksik saatlik ölçümlerini (traffic_measurements) elle doldurur.

Normalde gerek yok: `backfill_location_measurements` job'u her saat son 8 günü kendisi tamamlar.
Bu CLI daha eski aralıklar içindir. Aynı mantığı kullanır (idempotent; mevcut saatlere ve
seed/CSV satırlarına dokunmaz). Kaynaklar: segment_traffic_15m → bin deposu (SEGFC_BINS_DIR)
→ yerel arşiv kopyaları (ARCHIVE_LOCAL_DIR) → isteğe bağlı B2 indirme remote'u (--b2-days N; gün
başına indirip özetler, geçici dosyaları siler).

Kullanım:
  python -m src.scripts.backfill_location_measurements --from 2026-06-01 [--to 2026-06-30] [--b2-days 0]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from config.settings import get_settings
from src.services.location_measurements import backfill_missing, floor_hour

logger = logging.getLogger(__name__)


class _CliLocalFetcher:
    def __init__(self, settings, store) -> None:
        self._archive = settings.archive
        self._seg = settings.segment_forecast
        self._store = store

    async def can_fetch(self, day: date) -> bool:
        from src.segment_forecast.ingest import day_files

        return bool(await asyncio.to_thread(day_files, Path(self._archive.local_dir), day))

    async def fetch(self, day: date) -> None:
        from src.segment_forecast.ingest import ingest_local

        spill = Path(self._seg.tmp_dir) / "segfc_local"
        try:
            stats = await asyncio.to_thread(
                ingest_local, Path(self._archive.local_dir), self._store, day, day,
                self._seg.bin_minutes, True, self._seg.duckdb_threads,
                memory_limit=self._seg.duckdb_memory_limit, spill_dir=spill,
            )
            logger.info("Yerel arşiv %s: %s", day, stats)
        finally:
            shutil.rmtree(spill, ignore_errors=True)


class _CliB2Fetcher:
    def __init__(self, settings, store) -> None:
        self._archive = settings.archive
        self._seg = settings.segment_forecast
        self._store = store

    async def can_fetch(self, day: date) -> bool:
        from src.infrastructure.rclone import download_remote

        return bool(self._archive.enabled and download_remote(self._archive))

    async def fetch(self, day: date) -> None:
        from src.segment_forecast.ingest import ingest_from_b2

        base = Path(self._seg.tmp_dir) / "segfc_ingest"
        try:
            stats = await asyncio.to_thread(
                ingest_from_b2, self._archive, self._store, day, day, base,
                self._seg.bin_minutes, True, self._seg.duckdb_threads,
                memory_limit=self._seg.duckdb_memory_limit,
            )
            logger.info("B2 %s: %s", day, stats)
        finally:
            shutil.rmtree(base, ignore_errors=True)


def _day(value: str) -> date:
    return date.fromisoformat(value)


async def run(start: date, end: date, b2_days: int) -> dict:
    from src.infrastructure.database.connection import AsyncSessionLocal, engine
    from src.segment_forecast.store import BinStore

    settings = get_settings()
    lo = datetime(start.year, start.month, start.day, tzinfo=timezone.utc)
    hi = min(
        datetime(end.year, end.month, end.day, tzinfo=timezone.utc) + timedelta(days=1),
        floor_hour(datetime.now(timezone.utc)),
    )
    store = BinStore(settings.segment_forecast.bins_dir)
    b2 = _CliB2Fetcher(settings, store) if b2_days > 0 else None
    local = _CliLocalFetcher(settings, store)
    try:
        report = await backfill_missing(
            AsyncSessionLocal, lo, hi, store, b2, b2_budget=b2_days, local=local, local_budget=(hi - lo).days + 1,
        )
    finally:
        await engine.dispose()
    return report.as_dict()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="start", type=_day, required=True, help="Başlangıç günü (UTC, dahil)")
    parser.add_argument("--to", dest="end", type=_day, default=None, help="Bitiş günü (UTC, dahil; varsayılan bugün)")
    parser.add_argument("--b2-days", type=int, default=0,
                        help="Diğer kaynaklarda bulunamayan en fazla kaç gün B2'den indirilsin (varsayılan 0)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    end = args.end or datetime.now(timezone.utc).date()
    if end < args.start:
        parser.error("--to, --from'dan önce olamaz")
    report = asyncio.run(run(args.start, end, max(0, args.b2_days)))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
