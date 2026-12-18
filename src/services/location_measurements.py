"""TKM segment verisinden saatlik lokasyon ölçümü (traffic_measurements) üretimi.

Bir lokasyonun saatlik hızı: saatin her 15 dk'lık bin'inde lokasyon segmentlerinin hız
medyanlarının ortalaması, ardından bu bin değerlerinin ortalaması (her bin eşit ağırlıkta).
En az MIN_VALID_BINS geçerli bin yoksa o saat yazılmaz.

Eksik saatleri dolduran kaynaklar, ucuzdan pahalıya:
  segment_traffic_15m (canlı, 21 gün) → bin deposu (günlük parquet) → yerel arşiv kopyası
  (ARCHIVE_LOCAL_DIR, verified saatler ARCHIVE_LOCAL_KEEP_DAYS gün) → B2 indirme remote'u (gün başına)
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

import numpy as np
import pandas as pd
from sqlalchemy import text

from src.core.entities.models import location_direction

logger = logging.getLogger(__name__)

SOURCE = "tkm_segment"
MIN_VALID_BINS = 2
MAX_SPEED = 120.0
HOUR = timedelta(hours=1)
# Günün son saatinin arşivlenip yüklenmesi için pay (archive_segment_traffic her saat :10).
DAY_SETTLE = timedelta(hours=2)

SessionFactory = Callable[[], Any]


@dataclass(frozen=True)
class MappedLocation:
    id: int
    code: str
    segment_ids: tuple[int, ...]

    @property
    def direction(self) -> str:
        return location_direction(self.code).value


@dataclass(frozen=True)
class HourlySpeed:
    location_id: int
    hour: datetime
    speed: float
    n_bins: int


def floor_hour(ts: datetime) -> datetime:
    return ts.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


def density_index(speed: float) -> float:
    return round(max(0.0, min(1.0, 1.0 - speed / MAX_SPEED)), 4)


def _flatten(locations: list[MappedLocation]) -> tuple[list[int], list[int]]:
    loc_ids: list[int] = []
    seg_ids: list[int] = []
    for loc in locations:
        for sid in loc.segment_ids:
            loc_ids.append(loc.id)
            seg_ids.append(sid)
    return loc_ids, seg_ids


_LOCATIONS_SQL = text("""
    SELECT id, code, segment_ids
    FROM traffic_locations
    WHERE is_active AND segment_ids IS NOT NULL AND cardinality(segment_ids) > 0
    ORDER BY id
""")

_HOURLY_FROM_15M_SQL = text("""
    WITH m AS (
        SELECT *
        FROM unnest(CAST(:loc_ids AS integer[]), CAST(:seg_ids AS integer[])) AS m(location_id, segment_id)
    ),
    per_bin AS (
        SELECT m.location_id, b.bin_start, avg(b.speed_kmh) AS speed
        FROM segment_traffic_15m b
        JOIN m ON m.segment_id = b.segment_id
        WHERE b.bin_start >= :lo AND b.bin_start < :hi
          AND b.speed_kmh IS NOT NULL
        GROUP BY m.location_id, b.bin_start
    )
    SELECT location_id,
           to_timestamp(floor(extract(epoch FROM bin_start) / 3600) * 3600) AS hour,
           avg(speed) AS speed,
           count(*)   AS n_bins
    FROM per_bin
    GROUP BY 1, 2
    HAVING count(*) >= :min_bins
""")

# Seed/CSV satırlarının üzerine yazmamak için güncelleme yalnız aynı kaynaktaki satırda.
_UPSERT_SQL = text("""
    INSERT INTO traffic_measurements
        (time, location_id, vehicle_count, average_speed, density_index, direction, source)
    VALUES (:time, :location_id, NULL, :speed, :density, :direction, :source)
    ON CONFLICT (time, location_id) DO UPDATE SET
        average_speed = EXCLUDED.average_speed,
        density_index = EXCLUDED.density_index,
        direction     = EXCLUDED.direction
    WHERE traffic_measurements.source = EXCLUDED.source
""")

_EXISTING_SQL = text("""
    SELECT location_id, time
    FROM traffic_measurements
    WHERE location_id = ANY(:ids) AND time >= :lo AND time < :hi
""")

_VALUES_SQL = text("""
    SELECT location_id, time, average_speed, source
    FROM traffic_measurements
    WHERE location_id = ANY(:ids) AND time >= :lo AND time < :hi
""")


async def load_mapped_locations(session: Any) -> list[MappedLocation]:
    rows = (await session.execute(_LOCATIONS_SQL)).all()
    return [MappedLocation(r.id, r.code, tuple(int(s) for s in r.segment_ids)) for r in rows]


async def hourly_from_15m(
    session: Any, locations: list[MappedLocation], lo: datetime, hi: datetime,
) -> list[HourlySpeed]:
    loc_ids, seg_ids = _flatten(locations)
    if not loc_ids or lo >= hi:
        return []
    rows = (await session.execute(_HOURLY_FROM_15M_SQL, {
        "loc_ids": loc_ids, "seg_ids": seg_ids, "lo": lo, "hi": hi, "min_bins": MIN_VALID_BINS,
    })).all()
    return [HourlySpeed(r.location_id, r.hour, float(r.speed), int(r.n_bins)) for r in rows]


def hourly_from_bins(
    df: pd.DataFrame, locations: list[MappedLocation], min_bins: int = MIN_VALID_BINS,
) -> list[HourlySpeed]:
    """hourly_from_15m'in pandas karşılığı (bin deposu / B2 yolu); iki yol aynı sonucu verir."""
    loc_ids, seg_ids = _flatten(locations)
    if df.empty or not loc_ids:
        return []
    mapping = pd.DataFrame({"location_id": loc_ids, "segment_id": seg_ids})
    bins = df[["bin_start", "segment_id", "speed_kmh"]].dropna(subset=["speed_kmh"]).copy()
    bins["segment_id"] = bins["segment_id"].astype("int64")
    bins["speed_kmh"] = bins["speed_kmh"].astype("float64")
    bins = bins.merge(mapping, on="segment_id")
    if bins.empty:
        return []
    per_bin = bins.groupby(["location_id", "bin_start"], as_index=False)["speed_kmh"].mean()
    per_bin["hour"] = pd.to_datetime(per_bin["bin_start"], utc=True).dt.floor("h")
    hourly = (
        per_bin.groupby(["location_id", "hour"])
        .agg(speed=("speed_kmh", "mean"), n_bins=("speed_kmh", "size"))
        .reset_index()
    )
    hourly = hourly[hourly["n_bins"] >= min_bins]
    return [
        HourlySpeed(int(r.location_id), r.hour.to_pydatetime(), float(r.speed), int(r.n_bins))
        for r in hourly.itertuples(index=False)
    ]


async def upsert_hourly(session: Any, rows: list[HourlySpeed], locations: list[MappedLocation]) -> int:
    if not rows:
        return 0
    directions = {loc.id: loc.direction for loc in locations}
    params = [
        {
            "time": r.hour,
            "location_id": r.location_id,
            "speed": round(r.speed, 2),
            "density": density_index(r.speed),
            "direction": directions.get(r.location_id),
            "source": SOURCE,
        }
        for r in rows
    ]
    await session.execute(_UPSERT_SQL, params)
    return len(params)


async def materialize_range(
    session_factory: SessionFactory, lo: datetime, hi: datetime,
) -> int:
    """[lo, hi) aralığındaki saatleri segment_traffic_15m'den üretip upsert eder."""
    async with session_factory() as session:
        locations = await load_mapped_locations(session)
        rows = await hourly_from_15m(session, locations, lo, hi)
        n = await upsert_hourly(session, rows, locations)
        await session.commit()
    return n


async def find_missing_hours(
    session: Any, locations: list[MappedLocation], lo: datetime, hi: datetime,
) -> dict[date, set[tuple[int, datetime]]]:
    """[lo, hi) içinde ölçümü olmayan (lokasyon, saat) çiftleri, UTC gününe göre gruplu."""
    if not locations:
        return {}
    existing = {
        (r.location_id, r.time)
        for r in (await session.execute(
            _EXISTING_SQL, {"ids": [loc.id for loc in locations], "lo": lo, "hi": hi},
        )).all()
    }
    missing: dict[date, set[tuple[int, datetime]]] = defaultdict(set)
    t = floor_hour(lo)
    while t < hi:
        for loc in locations:
            if (loc.id, t) not in existing:
                missing[t.date()].add((loc.id, t))
        t += HOUR
    return dict(missing)


class BinDayStore(Protocol):
    def has_day(self, day: date) -> bool: ...
    def read_range(self, start: pd.Timestamp, end: pd.Timestamp,
                   segment_ids: np.ndarray | None = None) -> pd.DataFrame: ...


class DayFetcher(Protocol):
    async def can_fetch(self, day: date, hours: set[int]) -> bool:
        """hours: o gün hâlâ eksik olan lokasyon saatlerinin UTC saatleri."""
    async def fetch(self, day: date) -> None:
        """Günün ham arşivini özetleyip bin deposuyla birleştirir (BinStore.merge_day; asla kısaltmaz)."""


def day_settled(day: date, now: datetime) -> bool:
    """Gün bitti ve son saatinin arşivi için pay geçti; bugün ya da oturmamış gün depoya yazılmaz."""
    day_end = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(days=1)
    return now >= day_end + DAY_SETTLE


def local_hours_to_add(local_dir: str | Path, store: Any, day: date) -> set[int]:
    """Yerel arşiv kopyasında olup bin deposunda hiç bin'i olmayan UTC saatler."""
    from src.segment_forecast.ingest import day_files

    local = {int(f.parent.name.split("=", 1)[1]) for f in day_files(Path(local_dir), day)}
    return local - store.day_hours(day) if local else set()


B2DayFetcher = DayFetcher


@dataclass
class BackfillReport:
    missing_before: int = 0
    missing_after: int = 0
    filled: dict[str, int] = field(
        default_factory=lambda: {"segment_traffic_15m": 0, "bin_store": 0, "local_archive": 0, "b2": 0}
    )
    local_days: list[str] = field(default_factory=list)
    b2_days: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "missing_before": self.missing_before,
            "missing_after": self.missing_after,
            "filled": dict(self.filled),
            "local_days": list(self.local_days),
            "b2_days": list(self.b2_days),
        }


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return start, start + timedelta(days=1)


async def _rows_from_store(
    store: BinDayStore, day: date, locations: list[MappedLocation],
) -> list[HourlySpeed]:
    start, end = _day_bounds(day)
    seg_ids = np.array(sorted({s for loc in locations for s in loc.segment_ids}), dtype=np.int64)
    df = await asyncio.to_thread(store.read_range, pd.Timestamp(start), pd.Timestamp(end), seg_ids)
    return hourly_from_bins(df, locations)


async def _apply(
    session_factory: SessionFactory,
    rows: list[HourlySpeed],
    pending: set[tuple[int, datetime]],
    locations: list[MappedLocation],
) -> int:
    usable = [r for r in rows if (r.location_id, r.hour) in pending]
    if not usable:
        return 0
    async with session_factory() as session:
        await upsert_hourly(session, usable, locations)
        await session.commit()
    pending.difference_update((r.location_id, r.hour) for r in usable)
    return len(usable)


async def backfill_missing(
    session_factory: SessionFactory,
    lo: datetime,
    hi: datetime,
    store: BinDayStore | None,
    b2: DayFetcher | None = None,
    b2_budget: int = 1,
    *,
    local: DayFetcher | None = None,
    local_budget: int = 2,
) -> BackfillReport:
    """[lo, hi) aralığında eksik saatleri kaynak sırasıyla doldurur; en yeni gün önce
    (lag_1..lag_24 en çok son günü kullanır): 15m → bin deposu → yerel arşiv kopyası
    (çalıştırma başına ≤ local_budget gün) → B2 indirme remote'u (≤ b2_budget gün)."""
    report = BackfillReport()
    async with session_factory() as session:
        locations = await load_mapped_locations(session)
        missing = await find_missing_hours(session, locations, lo, hi)
    report.missing_before = sum(len(v) for v in missing.values())
    if not missing:
        return report

    used = {"local_archive": 0, "b2": 0}
    fetchers = [("local_archive", local, local_budget, report.local_days), ("b2", b2, b2_budget, report.b2_days)]
    for day in sorted(missing, reverse=True):
        pending = missing[day]
        hours = [h for _, h in pending]
        async with session_factory() as session:
            rows = await hourly_from_15m(session, locations, min(hours), max(hours) + HOUR)
        report.filled["segment_traffic_15m"] += await _apply(session_factory, rows, pending, locations)

        if pending and store is not None and store.has_day(day):
            rows = await _rows_from_store(store, day, locations)
            report.filled["bin_store"] += await _apply(session_factory, rows, pending, locations)

        for name, fetcher, budget, days in fetchers:
            if not pending or store is None or fetcher is None or used[name] >= budget:
                continue
            if not await fetcher.can_fetch(day, {h.hour for _, h in pending}):
                continue
            used[name] += 1
            days.append(day.isoformat())
            await fetcher.fetch(day)
            if store.has_day(day):
                rows = await _rows_from_store(store, day, locations)
                report.filled[name] += await _apply(session_factory, rows, pending, locations)

    report.missing_after = sum(len(v) for v in missing.values())
    return report


@dataclass
class RecomputeReport:
    days: int = 0
    written: dict[str, int] = field(default_factory=lambda: {"segment_traffic_15m": 0, "bin_store": 0})
    changed: int = 0
    unchanged: int = 0
    added: int = 0
    values: dict[tuple[int, datetime], tuple[float | None, float]] = field(default_factory=dict)
    not_recomputed: list[tuple[int, datetime]] = field(default_factory=list)

    def abs_deltas(self) -> list[float]:
        return [abs(new - old) for old, new in self.values.values() if old is not None]

    def as_dict(self) -> dict:
        deltas = self.abs_deltas()
        return {
            "days": self.days,
            "written": dict(self.written),
            "changed": self.changed,
            "unchanged": self.unchanged,
            "added": self.added,
            "mean_abs_delta_kmh": round(float(np.mean(deltas)), 2) if deltas else None,
            "max_abs_delta_kmh": round(float(np.max(deltas)), 2) if deltas else None,
            "not_recomputed": len(self.not_recomputed),
        }


async def recompute_history(
    session_factory: SessionFactory,
    store: BinDayStore | None,
    codes: list[str],
    lo: datetime,
    hi: datetime,
    *,
    dry_run: bool = False,
) -> RecomputeReport:
    """Seçilen lokasyonların [lo, hi) aralığındaki tkm_segment ölçümlerini güncel eşlemeyle yeniden
    hesaplar: önce segment_traffic_15m, kalan saatler bin deposundan. Idempotent; seed/CSV satırlarına
    dokunmaz. Kaynaklarda karşılığı bulunmayan eski satırlar silinmez, raporda sayılır."""
    async with session_factory() as session:
        mapped = {loc.code: loc for loc in await load_mapped_locations(session)}
        unknown = sorted(set(codes) - set(mapped))
        if unknown:
            raise ValueError(f"Eşlemesi olmayan ya da pasif lokasyon: {', '.join(unknown)}")
        locations = [mapped[c] for c in codes]
        existing: dict[tuple[int, datetime], float] = {}
        protected: set[tuple[int, datetime]] = set()
        for r in (await session.execute(_VALUES_SQL, {
            "ids": [loc.id for loc in locations], "lo": lo, "hi": hi,
        })).all():
            if r.source == SOURCE:
                existing[(r.location_id, r.time)] = float(r.average_speed)
            else:
                protected.add((r.location_id, r.time))

    report = RecomputeReport()
    day, last = lo.date(), (hi - timedelta(microseconds=1)).date()
    while day <= last:
        start, end = _day_bounds(day)
        start, end = max(start, lo), min(end, hi)
        day += timedelta(days=1)
        async with session_factory() as session:
            rows = await hourly_from_15m(session, locations, start, end)
        seen = {(r.location_id, r.hour) for r in rows}
        rows = [r for r in rows if (r.location_id, r.hour) not in protected]
        report.written["segment_traffic_15m"] += len(rows)
        if store is not None and store.has_day(start.date()):
            extra = [
                r for r in await _rows_from_store(store, start.date(), locations)
                if start <= r.hour < end and (r.location_id, r.hour) not in seen | protected
            ]
            report.written["bin_store"] += len(extra)
            rows += extra
        if not rows:
            continue
        report.days += 1
        for r in rows:
            key = (r.location_id, r.hour)
            old, new = existing.get(key), round(r.speed, 2)
            report.values[key] = (old, new)
            if old is None:
                report.added += 1
            elif abs(new - old) >= 0.005:
                report.changed += 1
            else:
                report.unchanged += 1
        if not dry_run:
            async with session_factory() as session:
                await upsert_hourly(session, rows, locations)
                await session.commit()

    report.not_recomputed = sorted(set(existing) - set(report.values))
    return report
