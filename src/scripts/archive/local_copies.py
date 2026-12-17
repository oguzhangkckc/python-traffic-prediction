"""Yerel arşiv kopyalarının (ARCHIVE_LOCAL_DIR) tutulma süresi.

Yalnız verified/cleaned saatlerin kopyası silinir: ARCHIVE_LOCAL_KEEP_DAYS günden eskiler her tur,
disk LOCAL_PRUNE_DISK_PCT'yi aşarsa kalanlar en eskiden başlayarak erken. Bitmemiş saatlerin
kopyası kurtarmanın tek kaynağıdır; asla silinmez.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.scripts.archive import state as arc_state

logger = logging.getLogger(__name__)

TABLE = "segment_traffic"
LOCAL_PRUNE_DISK_PCT = 80.0
_HOUR_DIR = re.compile(r"year=(\d{4})/month=(\d{2})/day=(\d{2})/hour=(\d{2})$")


@dataclass
class PruneReport:
    expired: int = 0
    early: int = 0
    freed_bytes: int = 0
    kept_unfinished: int = 0

    def as_dict(self) -> dict[str, int]:
        return {"expired": self.expired, "early": self.early, "freed_bytes": self.freed_bytes,
                "kept_unfinished": self.kept_unfinished}


def scan_local_hours(local_dir: Path | str, table: str = TABLE) -> dict[datetime, Path]:
    """Yerel kopyası olan saatler (saat → klasör)."""
    out: dict[datetime, Path] = {}
    for d in (Path(local_dir) / table).glob("year=*/month=*/day=*/hour=*"):
        m = _HOUR_DIR.search(d.as_posix())
        if m and d.is_dir():
            out[datetime(*(int(g) for g in m.groups()), tzinfo=timezone.utc)] = d
    return out


def remove_hour_dir(hour_dir: Path, root: Path) -> int:
    """Saat klasörünü siler, boş kalan day/month/year klasörlerini de; silinen bayt sayısını döner."""
    size = sum(f.stat().st_size for f in hour_dir.iterdir() if f.is_file())
    shutil.rmtree(hour_dir, ignore_errors=True)
    parent = hour_dir.parent
    while parent != root and root in parent.parents:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent
    return size


async def prune_local_copies(
    session_factory: Any,
    settings: Any,
    now: datetime,
    disk_pct: Callable[[], float | None],
) -> PruneReport:
    report = PruneReport()
    root = Path(settings.local_dir) / TABLE
    hours = await asyncio.to_thread(scan_local_hours, settings.local_dir, TABLE)
    if not hours:
        return report
    async with session_factory() as session:
        states = await arc_state.list_states(session, TABLE, min(hours), max(hours))
    archived = sorted(h for h in hours if h in states and states[h].status in arc_state.ARCHIVED)
    report.kept_unfinished = len(hours) - len(archived)

    keep_from = now - timedelta(days=settings.local_keep_days)
    remaining = []
    for h in archived:
        if h < keep_from:
            report.freed_bytes += await asyncio.to_thread(remove_hour_dir, hours[h], root)
            report.expired += 1
        else:
            remaining.append(h)

    pct = disk_pct()
    for h in remaining:
        if pct is None or pct <= LOCAL_PRUNE_DISK_PCT:
            break
        report.freed_bytes += await asyncio.to_thread(remove_hour_dir, hours[h], root)
        report.early += 1
        pct = disk_pct()
    if report.early:
        logger.warning("yerel kopya: disk %%%.0f üstünde, %d verified saat erken silindi", LOCAL_PRUNE_DISK_PCT,
                       report.early)
    return report
