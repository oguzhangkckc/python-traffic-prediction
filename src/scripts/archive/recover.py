"""Arşiv kurtarma CLI — recover_archive job'unun elle çalıştırılan hali.

DB'de verisi kalmamış arşivlenmemiş saatleri yerel kopyadan B2'ye yükler; yerel kopyası ve B2
nesnesi olmayanları 'lost' yapar (bkz. src/scripts/archive/recovery.py).

Kullanım:
  python -m src.scripts.archive.recover --dry-run     # yalnız rapor; DB/B2'de hiçbir şey değişmez
  python -m src.scripts.archive.recover --limit 24    # bu koşuda en fazla 24 saat yükle

Not: CLI kayıp özetini yalnız ekrana basar; Telegram mesajı job'dan (recover_archive) gider.
ARCHIVE_RECOVERY_ENABLED yalnız job'u durdurur; CLI ondan bağımsız çalışır (job kapalıyken rapor alınır).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime, timezone


async def _run(args: argparse.Namespace) -> int:
    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal, engine
    from src.scripts.archive.recovery import run_recovery

    settings = get_settings()
    try:
        report = await run_recovery(
            AsyncSessionLocal, settings.archive, datetime.now(timezone.utc),
            dry_run=args.dry_run, limit=args.limit,
        )
    finally:
        await engine.dispose()
    print("\n".join(report.lines()))
    if args.dry_run:
        print("--dry-run: işlem yapılmadı.")
    return 1 if report.failed else 0


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="Yalnız rapor; hiçbir şey değiştirme.")
    parser.add_argument("--limit", type=int, default=None,
                        help="Bu koşuda yüklenecek en fazla saat (varsayılan ARCHIVE_RECOVERY_HOURS_PER_RUN).")
    sys.exit(asyncio.run(_run(parser.parse_args())))


if __name__ == "__main__":
    main()
