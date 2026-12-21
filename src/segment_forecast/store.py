"""
15 dakikalık segment özetlerinin (bins) diskteki deposu ve yoğun panel matrisleri.

Depo düzeni (UTC gün bazlı):
    <root>/date=2026-11-05/bins.parquet

Kolonlar:
    bin_start        timestamp[us, UTC]   bin başlangıcı (collected_at'e göre)
    segment_id       int32
    speed_kmh        float32              bin içindeki snapshot hızlarının medyanı
    speed_mean       float32              ortalama (teşhis amaçlı)
    congestion_class int8                 TKM yoğunluk sınıfının medyanı (1..4), yoksa null
    n_obs            int16                bin içindeki geçerli snapshot sayısı

Aynı şema hem arşivden (ingest.py) hem canlı DB'den (segment_traffic_15m) üretilir;
böylece eğitim ve canlı tahmin aynı ön işlemeyi görür.
"""

from __future__ import annotations

import fcntl
import logging
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

logger = logging.getLogger(__name__)

BIN_SCHEMA = pa.schema([
    pa.field("bin_start", pa.timestamp("us", tz="UTC")),
    pa.field("segment_id", pa.int32()),
    pa.field("speed_kmh", pa.float32()),
    pa.field("speed_mean", pa.float32()),
    pa.field("congestion_class", pa.int8()),
    pa.field("n_obs", pa.int16()),
])


def normalize_bins_table(table: pa.Table) -> pa.Table:
    """Kolonları BIN_SCHEMA'ya göre sırala/cast et (eksik opsiyonel kolonları null ile doldur)."""
    cols = []
    for field in BIN_SCHEMA:
        if field.name in table.column_names:
            col = table.column(field.name)
            if field.name == "bin_start" and pa.types.is_timestamp(col.type) and col.type.tz is None:
                col = col.cast(pa.timestamp("us")).cast(pa.timestamp("us", tz="UTC"))
            cols.append(col.cast(field.type))
        else:
            cols.append(pa.nulls(table.num_rows, type=field.type))
    return pa.Table.from_arrays(cols, schema=BIN_SCHEMA)


class BinStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def day_path(self, day: date) -> Path:
        return self.root / f"date={day.isoformat()}" / "bins.parquet"

    def has_day(self, day: date) -> bool:
        return self.day_path(day).exists()

    def days(self) -> list[date]:
        if not self.root.exists():
            return []
        out = []
        for p in self.root.glob("date=*/bins.parquet"):
            try:
                out.append(date.fromisoformat(p.parent.name.split("=", 1)[1]))
            except ValueError:
                continue
        return sorted(out)

    def write_day(self, day: date, table: pa.Table) -> Path:
        path = self.day_path(day)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".parquet.tmp")
        pq.write_table(normalize_bins_table(table), tmp, compression="zstd")
        tmp.replace(path)  # atomik
        return path

    def day_hours(self, day: date) -> set[int]:
        """Günde en az bir bin'i olan UTC saatleri (yalnız bin_start okunur)."""
        path = self.day_path(day)
        if not path.exists():
            return set()
        col = pq.read_table(path, columns=["bin_start"]).column("bin_start")
        lo = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        inside = pc.and_(pc.greater_equal(col, pa.scalar(lo, col.type)),
                         pc.less(col, pa.scalar(lo + timedelta(days=1), col.type)))
        return {int(h) for h in pc.unique(pc.hour(pc.filter(col, inside))).to_pylist()}

    def segment_ids(self, start: pd.Timestamp, end: pd.Timestamp) -> np.ndarray:
        """[start, end) günlerinde görülen segmentler (artan sıralı; yalnız segment_id kolonu okunur)."""
        seen: set[int] = set()
        for d in _days_between(_utc(start), _utc(end)):
            p = self.day_path(d)
            if p.exists():
                col = pq.read_table(p, columns=["segment_id"]).column("segment_id")
                seen.update(pc.unique(col).to_pylist())
        return np.array(sorted(seen), dtype=np.int64)

    def day_rows(self, day: date) -> int:
        path = self.day_path(day)
        return pq.ParquetFile(path).metadata.num_rows if path.exists() else 0

    def merge_day(self, day: date, table: pa.Table) -> int:
        """Yeni satırları günün mevcut satırlarıyla birleştirir; (segment_id, bin_start) çakışmasında
        mevcut satır kalır, yani gün asla kısalmaz. Eklenen satır sayısını döner."""
        new = normalize_bins_table(table)
        with self._day_lock(day):
            path = self.day_path(day)
            if not path.exists():
                self.write_day(day, new)
                return new.num_rows
            old = normalize_bins_table(pq.read_table(path))
            keys = ["segment_id", "bin_start"]
            added = new.join(old.select(keys), keys=keys, join_type="left anti")
            if added.num_rows == 0:
                return 0
            merged = pa.concat_tables([old, normalize_bins_table(added)])
            self.write_day(day, merged.sort_by([("bin_start", "ascending"), ("segment_id", "ascending")]))
            return added.num_rows

    @contextmanager
    def _day_lock(self, day: date):
        # Worker job'ları ve docker exec ile koşan CLI aynı günü birleştirirse okuma-yazma arası kaybolmasın.
        lock = self.day_path(day).parent / ".lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        with open(lock, "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def read_range(
        self,
        start: pd.Timestamp,
        end: pd.Timestamp,
        segment_ids: np.ndarray | None = None,
    ) -> pd.DataFrame:
        """[start, end) aralığındaki bin'leri DataFrame olarak oku."""
        start = _utc(start)
        end = _utc(end)
        cols = ["bin_start", "segment_id", "speed_kmh", "congestion_class"]
        filters = None
        if segment_ids is not None and len(segment_ids) < 20000:
            # parquet okuma sırasında filtrele (segment parçaları halinde okurken bellek dostu)
            filters = [("segment_id", "in", [int(x) for x in segment_ids])]
        tables = []
        d = start.date()
        while d <= end.date():
            p = self.day_path(d)
            if p.exists():
                tables.append(pq.read_table(p, columns=cols, filters=filters))
            d += timedelta(days=1)
        if not tables:
            return pd.DataFrame(columns=cols)
        df = pa.concat_tables(tables).to_pandas()
        mask = (df["bin_start"] >= start) & (df["bin_start"] < end)
        if segment_ids is not None and filters is None:
            mask &= df["segment_id"].isin(segment_ids)
        return df.loc[mask].reset_index(drop=True)


def hour_ranges(hours) -> str:
    """[0, 1, 2, 5] → "00–02, 05"."""
    hours = sorted(hours)
    out, i = [], 0
    while i < len(hours):
        j = i
        while j + 1 < len(hours) and hours[j + 1] == hours[j] + 1:
            j += 1
        out.append(f"{hours[i]:02d}" if i == j else f"{hours[i]:02d}–{hours[j]:02d}")
        i = j + 1
    return ", ".join(out)


def _utc(ts) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    return ts.tz_localize("UTC") if ts.tz is None else ts.tz_convert("UTC")


def _days_between(start: pd.Timestamp, end: pd.Timestamp) -> list[date]:
    """[start, end) aralığının değdiği UTC günleri."""
    if end <= start:
        return []
    first, last = start.date(), (end - pd.Timedelta(microseconds=1)).date()
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


@dataclass
class Panel:
    """Yoğun (segment × zaman) matrisleri. Eksik değer: speed=NaN, cc=0."""

    seg_ids: np.ndarray      # (S,) int64, artan sıralı
    t0: pd.Timestamp         # ilk bin başlangıcı (UTC)
    bin_minutes: int
    speed: np.ndarray        # (S, T) float32
    cc: np.ndarray           # (S, T) int8, 0 = yok

    @property
    def S(self) -> int:
        return self.speed.shape[0]

    @property
    def T(self) -> int:
        return self.speed.shape[1]

    @property
    def bin_delta(self) -> pd.Timedelta:
        return pd.Timedelta(minutes=self.bin_minutes)

    def times(self, extra: int = 0) -> pd.DatetimeIndex:
        return pd.date_range(self.t0, periods=self.T + extra, freq=f"{self.bin_minutes}min")

    def index_of(self, ts) -> int:
        return int((_utc(ts) - self.t0) // self.bin_delta)

    def coverage(self) -> float:
        return float(np.isfinite(self.speed).mean()) if self.speed.size else 0.0


def empty_panel(seg_ids: np.ndarray, start: pd.Timestamp, end: pd.Timestamp, bin_minutes: int) -> Panel:
    seg_ids = np.asarray(seg_ids, dtype=np.int64)
    if len(seg_ids) > 1 and not (np.diff(seg_ids) > 0).all():
        raise ValueError("seg_ids artan sıralı olmalı")
    start = _utc(start)
    T = max(0, int((_utc(end) - start) // pd.Timedelta(minutes=bin_minutes)))
    S = len(seg_ids)
    return Panel(seg_ids=seg_ids, t0=start, bin_minutes=bin_minutes,
                 speed=np.full((S, T), np.nan, dtype=np.float32), cc=np.zeros((S, T), dtype=np.int8))


def fill_panel(panel: Panel, df: pd.DataFrame) -> int:
    """Uzun formatlı bin satırlarını panele yazar (listede olmayan segment / aralık dışı zaman atılır).
    Gün gün çağrılabilsin diye: bellek tüm aralığın değil tek çerçevenin boyutuna bağlı. Yazılan satır sayısı."""
    S, T = panel.S, panel.T
    if not len(df) or not S or T <= 0:
        return 0
    seg_ids = panel.seg_ids
    sid = df["segment_id"].to_numpy().astype(np.int64)
    row = np.searchsorted(seg_ids, sid)
    row_ok = (row < S) & (seg_ids[np.minimum(row, S - 1)] == sid)
    bs = pd.DatetimeIndex(df["bin_start"])
    if bs.tz is None:
        bs = bs.tz_localize("UTC")
    col = ((bs - panel.t0) // panel.bin_delta).to_numpy()
    ok = row_ok & (col >= 0) & (col < T)
    r, c = row[ok], col[ok]
    panel.speed[r, c] = df["speed_kmh"].to_numpy(dtype=np.float32, na_value=np.nan)[ok]
    if "congestion_class" in df.columns:
        ccv = pd.to_numeric(df["congestion_class"], errors="coerce").fillna(0).to_numpy()
        panel.cc[r, c] = np.clip(ccv[ok], 0, 127).astype(np.int8)
    return int(ok.sum())


def panel_from_frame(
    df: pd.DataFrame,
    start: pd.Timestamp,
    end: pd.Timestamp,
    bin_minutes: int,
    seg_ids: np.ndarray | None = None,
) -> Panel:
    """Uzun formatlı bin DataFrame'inden [start, end) aralığı için Panel üret.

    seg_ids verilirse panel satırları bu sırayla olur (artefakttaki segment listesi);
    listede olmayan segmentler atılır, veride olmayanlar NaN kalır.
    """
    if seg_ids is None:
        seg_ids = np.unique(df["segment_id"].to_numpy()).astype(np.int64)
    panel = empty_panel(seg_ids, start, end, bin_minutes)
    fill_panel(panel, df)
    return panel


def load_panel(
    store: BinStore,
    start: pd.Timestamp,
    end: pd.Timestamp,
    bin_minutes: int,
    seg_ids: np.ndarray | None = None,
    min_coverage: float = 0.0,
) -> Panel:
    """Depodan panel oku (gün gün; bellek panel + tek gün). min_coverage > 0 ise çok az verisi olan
    segmentleri at."""
    start, end = _utc(start), _utc(end)
    panel = empty_panel(store.segment_ids(start, end) if seg_ids is None else seg_ids, start, end, bin_minutes)
    for d in _days_between(start, end):
        lo = max(start, pd.Timestamp(d, tz="UTC"))
        hi = min(end, pd.Timestamp(d + timedelta(days=1), tz="UTC"))
        fill_panel(panel, store.read_range(lo, hi, segment_ids=seg_ids))
    if seg_ids is None and min_coverage > 0 and panel.S:
        cov = np.isfinite(panel.speed).mean(axis=1)
        keep = cov >= min_coverage
        dropped = int((~keep).sum())
        if dropped:
            logger.info("Panel: kapsaması < %.0f%% olan %d segment atıldı", min_coverage * 100, dropped)
        panel = Panel(panel.seg_ids[keep], panel.t0, bin_minutes, panel.speed[keep], panel.cc[keep])
    return panel
