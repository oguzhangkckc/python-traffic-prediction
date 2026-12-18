"""Eşlemesi değişen lokasyonların geçmiş saatlik ölçümlerini güncel segmentlerle yeniden hesaplar.

Kaynak: segment_traffic_15m, kalan saatler bin deposu (SEGFC_BINS_DIR). Yalnız source='tkm_segment'
satırları güncellenir; seed/CSV satırlarına dokunulmaz. Idempotent: tekrar koşmak aynı sonucu verir.
Kaynaklarda karşılığı olmayan eski satırlar silinmez, "not_recomputed" olarak sayılır.

Kullanım:
  python -m src.scripts.recompute_location_history --codes D100_15TEMMUZ_AVRUPA,D100_15TEMMUZ_AVRUPA_DONUS \\
      [--from 2026-11-14] [--to 2026-12-17] [--dry-run] [--show-day 2026-12-10]
--from verilmezse kaynakların en eski günü (15m tablosu ya da bin deposu), --to verilmezse son tam saat.
--show-day: o yerel (İstanbul) günün saatlik eski → yeni değerlerini basar.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import text

from config.settings import get_settings
from src.services.location_measurements import RecomputeReport, floor_hour, recompute_history

LOCAL_TZ = ZoneInfo("Europe/Istanbul")


def _day(value: str) -> date:
    return date.fromisoformat(value)


def _utc_day(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


async def _earliest_source(session_factory, store) -> datetime | None:
    async with session_factory() as session:
        first_15m = await session.scalar(text("SELECT min(bin_start) FROM segment_traffic_15m"))
    days = store.days()
    candidates = [t for t in (first_15m, _utc_day(days[0]) if days else None) if t is not None]
    return floor_hour(min(candidates)) if candidates else None


def day_table(report: RecomputeReport, codes_by_id: dict[int, str], day: date) -> list[str]:
    start = datetime(day.year, day.month, day.day, tzinfo=LOCAL_TZ)
    ids = sorted(codes_by_id)
    lines = ["saat (TR) | " + " | ".join(f"{codes_by_id[i]} eski → yeni" for i in ids)]
    for h in range(24):
        t = (start + timedelta(hours=h)).astimezone(timezone.utc)
        cells = []
        for i in ids:
            old, new = report.values.get((i, t), (None, None))
            cells.append(f"{'-' if old is None else f'{old:.1f}'} → {'-' if new is None else f'{new:.1f}'}")
        lines.append(f"{h:02d} | " + " | ".join(cells))
    return lines


async def run(args: argparse.Namespace) -> int:
    from src.infrastructure.database.connection import AsyncSessionLocal, engine
    from src.segment_forecast.store import BinStore
    from src.services.location_measurements import load_mapped_locations

    settings = get_settings()
    store = BinStore(settings.segment_forecast.bins_dir)
    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    try:
        lo = _utc_day(args.start) if args.start else await _earliest_source(AsyncSessionLocal, store)
        hi = floor_hour(datetime.now(timezone.utc))
        if args.end:
            hi = min(hi, _utc_day(args.end) + timedelta(days=1))
        if lo is None or lo >= hi:
            print("Yeniden hesaplanacak aralık yok (15m tablosu ve bin deposu boş).")
            return 0
        report = await recompute_history(AsyncSessionLocal, store, codes, lo, hi, dry_run=args.dry_run)
        async with AsyncSessionLocal() as session:
            codes_by_id = {loc.id: loc.code for loc in await load_mapped_locations(session) if loc.code in codes}
    finally:
        await engine.dispose()

    out = {"codes": codes, "from": lo.isoformat(), "to": hi.isoformat(), "dry_run": args.dry_run, **report.as_dict()}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if report.not_recomputed:
        sample = ", ".join(f"{codes_by_id.get(i, i)} {t:%Y-%m-%d %H:%M}" for i, t in report.not_recomputed[:5])
        print(f"Kaynakta karşılığı olmayan (değiştirilmedi): {len(report.not_recomputed)} — {sample}")
    if args.show_day:
        print("\n".join(day_table(report, codes_by_id, args.show_day)))
    if args.dry_run:
        print("--dry-run: yazılmadı.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--codes", required=True, help="Virgülle ayrılmış lokasyon kodları")
    parser.add_argument("--from", dest="start", type=_day, default=None, help="Başlangıç günü (UTC, dahil)")
    parser.add_argument("--to", dest="end", type=_day, default=None, help="Bitiş günü (UTC, dahil)")
    parser.add_argument("--dry-run", action="store_true", help="Hesapla ve raporla, yazma")
    parser.add_argument("--show-day", type=_day, default=None, help="Bu yerel günün saatlik eski → yeni tablosu")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
