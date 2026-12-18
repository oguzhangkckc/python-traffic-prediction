"""Haftalık yeniden eğitimin elle hali: retrain_location_models job'uyla aynı akış (src/services/retrain.py).

  python -m src.scripts.retrain_models --dry-run [--codes KUMKAPI,D100_KARTAL] [--report rapor.json]
  python -m src.scripts.retrain_models            # terfi eden sürümleri MODELS_DIR'e yazar, aktif eder, yedekler

--dry-run: DB'ye, model dizinine ve B2'ye yazmaz (backfill, şampiyon kaydı, terfi yok; yalnız hava önbelleği); karşılaştırmayı ve kararı raporlar.
--notify: özeti bildirim kanalına da gönderir (job her zaman gönderir).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path


async def run(args: argparse.Namespace) -> int:
    from config.settings import get_settings
    from src.infrastructure.cache.redis_manager import get_redis
    from src.infrastructure.database.connection import AsyncSessionLocal, engine
    from src.services.monitor_worker import build_alert_manager
    from src.services.retrain import notify_report, run_retrain

    settings = get_settings()
    codes = [c.strip() for c in args.codes.split(",")] if args.codes else None
    need_redis = args.notify or not (args.dry_run or args.no_backfill)
    redis = await get_redis() if need_redis else None
    alerts = build_alert_manager(redis, settings) if args.notify else None
    try:
        report = await run_retrain(AsyncSessionLocal, settings, datetime.now(timezone.utc), redis=redis,
                                   alerts=alerts, codes=codes, dry_run=args.dry_run,
                                   do_backfill=not args.no_backfill)
    finally:
        await engine.dispose()
    print(report.summary())
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(json.dumps(report.as_dict(), ensure_ascii=False, indent=1, default=str),
                                     encoding="utf-8")
        print(f"Rapor yazıldı: {args.report}")
    if alerts is not None:
        await notify_report(report, alerts, redis)
    return 1 if report.failed else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--codes", default=None, help="virgüllü lokasyon kodları (varsayılan: tüm eşlemeliler)")
    parser.add_argument("--report", default=None, help="tam raporun yazılacağı JSON dosyası")
    parser.add_argument("--no-backfill", action="store_true", help="eksik geçmiş saatleri doldurmayı atla")
    parser.add_argument("--notify", action="store_true", help="özeti bildirim kanalına gönder")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
