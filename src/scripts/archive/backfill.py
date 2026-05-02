"""Backfill CLI — geçmiş verileri B2'ye toplu taşıma.

Kullanım:
  # Kaç saat arşivlenecek say (export yapma):
  python -m src.scripts.archive.backfill --dry-run

  # Belirli aralığı arşivle:
  python -m src.scripts.archive.backfill \\
    --from 2026-01-01T00:00:00Z \\
    --to   2026-05-01T23:00:00Z \\
    --batch-size 24 \\
    --delay-seconds 2

  # Kaldığı yerden devam (verified/cleaned olanları atlar):
  python -m src.scripts.archive.backfill --batch-size 48

Notlar:
  - Interrupt-safe: Ctrl+C sırasında çalışan saat tamamlanır, yarım bırakılmaz.
  - Idempotent: verified/cleaned saatler otomatik atlanır.
  - ARCHIVE_ENABLED=false olsa bile çalışır (manuel operasyon için).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)


def _parse_dt(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.replace(minute=0, second=0, microsecond=0)


async def _run(args: argparse.Namespace) -> int:
    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.scripts.archive import state as arc_state
    from src.scripts.archive.pipeline import archive_one_hour

    settings = get_settings()
    arc_settings = settings.archive

    now = datetime.now(tz=timezone.utc).replace(minute=0, second=0, microsecond=0)

    from_dt = _parse_dt(args.from_dt) if args.from_dt else None
    to_dt = _parse_dt(args.to_dt) if args.to_dt else now - timedelta(hours=arc_settings.hour_lag)

    # from verilmediyse DB'deki en eski saati bul
    if from_dt is None:
        async with AsyncSessionLocal() as session:
            from sqlalchemy import text
            result = await session.execute(
                text("SELECT date_trunc('hour', MIN(collected_at)) FROM segment_traffic")
            )
            oldest = result.scalar_one_or_none()
        if oldest is None:
            print("DB'de segment_traffic verisi bulunamadı.")
            return 0
        from_dt = oldest.replace(tzinfo=timezone.utc) if oldest.tzinfo is None else oldest

    # Tüm saatleri listele
    all_hours: list[datetime] = []
    cursor = from_dt
    while cursor <= to_dt:
        all_hours.append(cursor)
        cursor += timedelta(hours=1)

    if not all_hours:
        print("İşlenecek saat bulunamadı.")
        return 0

    # verified/cleaned olanları filtrele
    to_process: list[datetime] = []
    async with AsyncSessionLocal() as session:
        for hour in all_hours:
            row = await arc_state.get(session, "segment_traffic", hour)
            if row and row.status in ("verified", "cleaned"):
                continue
            to_process.append(hour)

    print(f"Toplam: {len(all_hours)} saat | Atlanacak (zaten arşivli): {len(all_hours) - len(to_process)} | İşlenecek: {len(to_process)}")

    if args.dry_run:
        if to_process:
            print(f"İlk saat: {to_process[0].isoformat()}")
            print(f"Son saat: {to_process[-1].isoformat()}")
        print("--dry-run: işlem yapılmadı.")
        return 0

    batch_size = args.batch_size or arc_settings.backfill_batch_size
    delay = args.delay_seconds if args.delay_seconds is not None else arc_settings.backfill_delay_seconds

    ok = 0
    failed = 0

    for i, hour in enumerate(to_process, 1):
        try:
            async with AsyncSessionLocal() as session:
                await archive_one_hour(session, arc_settings, hour)
            ok += 1
            print(f"[{i}/{len(to_process)}] {hour.isoformat()} ✓")
        except Exception as exc:
            failed += 1
            print(f"[{i}/{len(to_process)}] {hour.isoformat()} HATA: {exc}", file=sys.stderr)

        # Batch aralarında bekleme
        if i % batch_size == 0 and i < len(to_process):
            print(f"--- batch tamamlandı ({i}/{len(to_process)}), {delay}s bekleniyor ---")
            await asyncio.sleep(delay)
        elif delay > 0:
            await asyncio.sleep(delay)

    print(f"\nBitti: {ok} başarılı, {failed} hatalı")
    return 1 if failed else 0


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    parser = argparse.ArgumentParser(
        description="Geçmiş segment_traffic verisini B2'ye toplu arşivler."
    )
    parser.add_argument(
        "--from", dest="from_dt", default=None,
        metavar="YYYY-MM-DDTHH:MM:SSZ",
        help="Başlangıç saati (dahil). Verilmezse DB'deki en eski satır kullanılır.",
    )
    parser.add_argument(
        "--to", dest="to_dt", default=None,
        metavar="YYYY-MM-DDTHH:MM:SSZ",
        help="Bitiş saati (dahil). Verilmezse şu an - HOUR_LAG kullanılır.",
    )
    parser.add_argument(
        "--batch-size", type=int, default=None,
        help="Kaç saatte bir kısa bekleme yapılır (default: ARCHIVE_BACKFILL_BATCH_SIZE).",
    )
    parser.add_argument(
        "--delay-seconds", type=float, default=None,
        help="Saatler arası bekleme süresi saniye (default: ARCHIVE_BACKFILL_DELAY_SECONDS).",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Sadece kaç saat işlenecek say, gerçek export yapma.",
    )

    args = parser.parse_args()
    exit_code = asyncio.run(_run(args))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
