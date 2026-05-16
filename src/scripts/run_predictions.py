"""
ARQ cron'unu beklemeden tüm aktif lokasyonlar için 1-24h tahmini manuel tetikler.

Kullanım:
    python -m src.scripts.run_predictions
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.services.worker import generate_predictions

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


async def main() -> None:
    await generate_predictions(ctx={})


if __name__ == "__main__":
    asyncio.run(main())
