"""
Arşiv (saatlik ham parquet) → 15 dakikalık segment özetleri.

Arşiv düzeni (src/scripts/archive/config.py ile aynı):
    <archive_root>/segment_traffic/year=2026/month=11/day=05/hour=13/segment_traffic_2026-11-05_13.parquet

İki kullanım:
  1) Arşivin yerel bir kopyası varsa (rclone copy/sync ile indirilmiş):
        ingest_local(archive_root, store, start_day, end_day)
  2) Disk kısıtlıysa (Raspberry Pi): her günü B2'den geçici klasöre indir → özetle → sil:
        ingest_from_b2(archive_settings, store, start_day, end_day, tmp_dir)

Toplama DuckDB ile yapılır: bir günlük ham veri (~17M satır) birkaç saniyede özetlenir.
Aynı mantık canlı tarafta Postgres SQL'i ile uygulanır (worker.aggregate_segment_bins):
    bin_start = floor(epoch(collected_at) / bin) * bin
    speed     = median(speed_kmh)   (1 <= speed <= 180)
    class     = median_disc(congestion_class)
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from datetime import date, timedelta
from pathlib import Path

import pyarrow as pa

from src.segment_forecast.store import BinStore

logger = logging.getLogger(__name__)

TABLE = "segment_traffic"
MIN_VALID_SPEED = 1.0
MAX_VALID_SPEED = 180.0


def day_glob(archive_root: Path, day: date) -> str:
    return str(
        archive_root / TABLE / f"year={day.year}" / f"month={day.month:02d}"
        / f"day={day.day:02d}" / "hour=*" / "*.parquet"
    )


def day_files(archive_root: Path, day: date) -> list[Path]:
    base = archive_root / TABLE / f"year={day.year}" / f"month={day.month:02d}" / f"day={day.day:02d}"
    return sorted(base.glob("hour=*/*.parquet"))


def aggregate_files(files: list[Path], bin_minutes: int = 15, threads: int | None = None) -> pa.Table:
    """Ham parquet dosyalarını bin'lere özetle (DuckDB)."""
    import duckdb

    if not files:
        return pa.table({})
    con = duckdb.connect()
    try:
        con.execute("SET TimeZone='UTC'")
        if threads:
            con.execute(f"SET threads={int(threads)}")
        bin_s = int(bin_minutes) * 60
        file_list = [str(f) for f in files]
        q = f"""
            SELECT
                to_timestamp(floor(epoch(collected_at) / {bin_s}) * {bin_s}) AS bin_start,
                CAST(segment_id AS INTEGER)                                AS segment_id,
                CAST(median(speed_kmh) AS FLOAT)                           AS speed_kmh,
                CAST(avg(speed_kmh) AS FLOAT)                              AS speed_mean,
                CAST(quantile_disc(congestion_class, 0.5) AS TINYINT)      AS congestion_class,
                CAST(count(*) AS SMALLINT)                                 AS n_obs
            FROM read_parquet({_sql_list(file_list)}, union_by_name = true)
            WHERE speed_kmh BETWEEN {MIN_VALID_SPEED} AND {MAX_VALID_SPEED}
              AND collected_at IS NOT NULL
            GROUP BY 1, 2
            ORDER BY 1, 2
        """
        return _to_arrow(con.sql(q))
    finally:
        con.close()


def _sql_list(items: list[str]) -> str:
    return "[" + ", ".join("'" + i.replace("'", "''") + "'" for i in items) + "]"


def _to_arrow(result) -> pa.Table:
    """DuckDB sürümleri arasında arrow dönüşümü (1.x: fetch_arrow_table, 2.x: to_arrow_table)."""
    for name in ("to_arrow_table", "fetch_arrow_table"):
        fn = getattr(result, name, None)
        if fn is not None:
            return fn()
    out = result.arrow()
    return out.read_all() if hasattr(out, "read_all") else out


def _iter_days(start_day: date, end_day: date):
    d = start_day
    while d <= end_day:
        yield d
        d += timedelta(days=1)


def ingest_local(
    archive_root: str | Path,
    store: BinStore,
    start_day: date,
    end_day: date,
    bin_minutes: int = 15,
    overwrite: bool = False,
    threads: int | None = None,
) -> dict:
    """Yerel arşiv kopyasından [start_day, end_day] (UTC günleri, dahil) aralığını özetle."""
    archive_root = Path(archive_root)
    stats = {"days_written": 0, "days_skipped": 0, "days_missing": 0, "rows": 0, "missing_hours": {}}
    for day in _iter_days(start_day, end_day):
        if store.has_day(day) and not overwrite:
            stats["days_skipped"] += 1
            continue
        files = day_files(archive_root, day)
        if not files:
            stats["days_missing"] += 1
            logger.warning("ingest: %s için arşiv dosyası yok", day)
            continue
        hours = {int(f.parent.name.split("=")[1]) for f in files}
        missing = sorted(set(range(24)) - hours)
        if missing:
            stats["missing_hours"][day.isoformat()] = missing
        table = aggregate_files(files, bin_minutes, threads)
        store.write_day(day, table)
        stats["days_written"] += 1
        stats["rows"] += table.num_rows
        logger.info(
            "ingest: %s → %d bin satırı (%d saat dosyası%s)",
            day, table.num_rows, len(files),
            f", eksik saatler: {missing}" if missing else "",
        )
    return stats


# ── B2 (rclone) ────────────────────────────────────────────────────────────────

def _rclone_base(archive_settings) -> list[str]:
    cmd = [archive_settings.rclone_bin]
    if archive_settings.rclone_config:
        cmd += ["--config", archive_settings.rclone_config]
    cmd += list(getattr(archive_settings, "rclone_extra_argv", []) or [])
    return cmd


def rclone_copy_days(archive_settings, dest_root: Path, days: list[date], transfers: int = 8) -> None:
    """Verilen günlerin ham arşiv dosyalarını B2'den dest_root altına kopyala."""
    dest_root = Path(dest_root)
    # rclone filtre kuralları sırayla değerlendirilir, ilk eşleşen kazanır:
    # önce checksum/manifest'i dışla, sonra istenen günleri al, gerisini dışla.
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
        fh.write("- *.sha256\n- manifest.json\n")
        for d in days:
            fh.write(f"+ /year={d.year}/month={d.month:02d}/day={d.day:02d}/**\n")
        fh.write("- **\n")
        filter_file = fh.name
    try:
        cmd = _rclone_base(archive_settings) + [
            "copy",
            f"{archive_settings.b2_remote}/{TABLE}",
            str(dest_root / TABLE),
            "--filter-from", filter_file,
            "--transfers", str(transfers),
            "--checkers", str(transfers * 2),
            "--fast-list",
        ]
        logger.info("rclone: %d gün indiriliyor → %s", len(days), dest_root)
        subprocess.run(cmd, check=True, timeout=max(600, 300 * len(days)))
    finally:
        Path(filter_file).unlink(missing_ok=True)


def ingest_from_b2(
    archive_settings,
    store: BinStore,
    start_day: date,
    end_day: date,
    tmp_dir: str | Path | None = None,
    bin_minutes: int = 15,
    overwrite: bool = False,
    threads: int | None = None,
) -> dict:
    """Her günü B2'den geçici klasöre indir, özetle, ham dosyaları sil (disk dostu)."""
    stats = {"days_written": 0, "days_skipped": 0, "days_missing": 0, "rows": 0, "missing_hours": {}}
    base_tmp = Path(tmp_dir) if tmp_dir else Path(tempfile.gettempdir()) / "segfc_ingest"
    for day in _iter_days(start_day, end_day):
        if store.has_day(day) and not overwrite:
            stats["days_skipped"] += 1
            continue
        work = base_tmp / day.isoformat()
        try:
            rclone_copy_days(archive_settings, work, [day])
            s = ingest_local(work, store, day, day, bin_minutes, overwrite=True, threads=threads)
            for k in ("days_written", "days_missing", "rows"):
                stats[k] += s[k]
            stats["missing_hours"].update(s["missing_hours"])
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return stats
