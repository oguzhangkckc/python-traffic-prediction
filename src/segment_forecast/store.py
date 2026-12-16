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

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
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


def _utc(ts) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    return ts.tz_localize("UTC") if ts.tz is None else ts.tz_convert("UTC")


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
    start = _utc(start)
    end = _utc(end)
    delta = pd.Timedelta(minutes=bin_minutes)
    T = int((end - start) // delta)
    if seg_ids is None:
        seg_ids = np.unique(df["segment_id"].to_numpy()).astype(np.int64)
    else:
        seg_ids = np.asarray(seg_ids, dtype=np.int64)
    order = np.argsort(seg_ids)
    if not np.array_equal(order, np.arange(len(seg_ids))):
        raise ValueError("seg_ids artan sıralı olmalı")

    S = len(seg_ids)
    speed = np.full((S, T), np.nan, dtype=np.float32)
    cc = np.zeros((S, T), dtype=np.int8)
    if len(df) and S and T > 0:
        sid = df["segment_id"].to_numpy().astype(np.int64)
        row = np.searchsorted(seg_ids, sid)
        row_ok = (row < S) & (seg_ids[np.minimum(row, S - 1)] == sid)
        bs = pd.DatetimeIndex(df["bin_start"])
        if bs.tz is None:
            bs = bs.tz_localize("UTC")
        col = ((bs - start) // delta).to_numpy()
        ok = row_ok & (col >= 0) & (col < T)
        r, c = row[ok], col[ok]
        speed[r, c] = df["speed_kmh"].to_numpy(dtype=np.float32, na_value=np.nan)[ok]
        if "congestion_class" in df.columns:
            ccv = pd.to_numeric(df["congestion_class"], errors="coerce").fillna(0).to_numpy()
            cc[r, c] = np.clip(ccv[ok], 0, 127).astype(np.int8)
    return Panel(seg_ids=seg_ids, t0=start, bin_minutes=bin_minutes, speed=speed, cc=cc)


def load_panel(
    store: BinStore,
    start: pd.Timestamp,
    end: pd.Timestamp,
    bin_minutes: int,
    seg_ids: np.ndarray | None = None,
    min_coverage: float = 0.0,
) -> Panel:
    """Depodan panel oku. min_coverage > 0 ise çok az verisi olan segmentleri at."""
    df = store.read_range(start, end, segment_ids=seg_ids)
    panel = panel_from_frame(df, start, end, bin_minutes, seg_ids)
    if seg_ids is None and min_coverage > 0 and panel.S:
        cov = np.isfinite(panel.speed).mean(axis=1)
        keep = cov >= min_coverage
        dropped = int((~keep).sum())
        if dropped:
            logger.info("Panel: kapsaması < %.0f%% olan %d segment atıldı", min_coverage * 100, dropped)
        panel = Panel(panel.seg_ids[keep], panel.t0, bin_minutes, panel.speed[keep], panel.cc[keep])
    return panel
