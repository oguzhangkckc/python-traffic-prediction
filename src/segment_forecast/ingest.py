"""
Arşiv (saatlik ham parquet) → 15 dakikalık segment özetleri.

Arşiv düzeni (src/scripts/archive/config.py ile aynı):
    <archive_root>/segment_traffic/year=2026/month=11/day=05/hour=13/segment_traffic_2026-11-05_13.parquet

İki kullanım:
  1) Arşivin yerel bir kopyası varsa (rclone copy/sync ile indirilmiş):
        ingest_local(archive_root, store, start_day, end_day)
  2) Disk kısıtlıysa (Raspberry Pi): her günü B2'den geçici klasöre indir → özetle → sil:
        ingest_from_b2(archive_settings, store, start_day, end_day, tmp_dir)

Toplama DuckDB ile, saat dosyası başına bir sorguyla yapılır (bellek günün değil saatin hacmine bağlı).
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
from itertools import pairwise
from pathlib import Path

import pyarrow as pa

from src.segment_forecast.store import BinStore

logger = logging.getLogger(__name__)

TABLE = "segment_traffic"
MIN_VALID_SPEED = 1.0
MAX_VALID_SPEED = 180.0
# Pi'de saat başına sorguya 2 iş parçacığı yeter; fazlası her thread'in tamponuyla belleği büyütür
MAX_DUCKDB_THREADS = 2


def day_glob(archive_root: Path, day: date) -> str:
    return str(
        archive_root / TABLE / f"year={day.year}" / f"month={day.month:02d}"
        / f"day={day.day:02d}" / "hour=*" / "*.parquet"
    )


def day_files(archive_root: Path, day: date) -> list[Path]:
    base = archive_root / TABLE / f"year={day.year}" / f"month={day.month:02d}" / f"day={day.day:02d}"
    return sorted(base.glob("hour=*/*.parquet"))


def aggregate_files(
    files: list[Path],
    bin_minutes: int = 15,
    threads: int | None = None,
    *,
    memory_limit: str | None = None,
    spill_dir: str | Path | None = None,
) -> pa.Table:
    """Ham parquet dosyalarını bin'lere özetle (DuckDB), saat dizini başına ayrı sorguyla.

    Arşivde her saat dosyası yalnız kendi saatinin satırlarını taşır (exporter) ve bin süresi saati böler:
    bin'ler saat sınırını aşmaz, saat grupları ayrıktır. Sonuçlar Arrow'da birleşir; DuckDB'nin tepe
    belleği günün değil tek saatin hacmine bağlıdır (Pi'de tam gün tek sorguda memory_limit'i aşıyordu:
    medyan bütün değerleri bellekte tutar, spill_dir'e taşamaz). Ayrıklık yine denetlenir; bozuksa tek sorgu.
    """
    if not files:
        return pa.table({})
    bin_s = int(bin_minutes) * 60
    groups = _hour_groups(files)
    con = _connect(threads, memory_limit, spill_dir)
    try:
        if len(groups) == 1 or 3600 % bin_s:
            return _aggregate(con, files, bin_s)
        merged = _concat_disjoint([_aggregate(con, group, bin_s) for group in groups])
        if merged is not None:
            return merged
        logger.warning("ingest: saat dosyalarının bin aralıkları çakışıyor (%d dosya); tek sorguyla toplanıyor",
                       len(files))
        return _aggregate(con, files, bin_s)
    finally:
        con.close()


def _duckdb_threads(threads: int | None) -> int:
    return max(1, min(int(threads or MAX_DUCKDB_THREADS), MAX_DUCKDB_THREADS))


def _connect(threads: int | None, memory_limit: str | None, spill_dir: str | Path | None):
    import duckdb

    con = duckdb.connect()
    try:
        # Eksik eklentiyi DuckDB kendi HTTPS istemcisiyle indirmesin: tek ağ yolu rclone (indirme remote'u)
        con.execute("SET autoinstall_known_extensions=false")
        con.execute("SET autoload_known_extensions=false")
        con.execute("SET TimeZone='UTC'")
        con.execute("SET preserve_insertion_order=false")
        con.execute(f"SET threads={_duckdb_threads(threads)}")
        if memory_limit:
            con.execute(f"SET memory_limit='{_sql_literal(memory_limit)}'")
        if spill_dir:
            Path(spill_dir).mkdir(parents=True, exist_ok=True)
            con.execute(f"SET temp_directory='{_sql_literal(str(spill_dir))}'")
    except Exception:
        con.close()
        raise
    return con


def _hour_groups(files: list[Path]) -> list[list[Path]]:
    groups: dict[Path, list[Path]] = {}
    for f in files:
        groups.setdefault(Path(f).parent, []).append(Path(f))
    return list(groups.values())


def _aggregate(con, files: list[Path], bin_s: int) -> pa.Table:
    return _to_arrow(con.sql(_aggregate_sql([str(f) for f in files], bin_s)))


def _aggregate_sql(file_list: list[str], bin_s: int) -> str:
    return f"""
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


def _concat_disjoint(parts: list[pa.Table]) -> pa.Table | None:
    """Bin aralıkları ayrık parçaları zaman sırasıyla birleştirir (her parça kendi içinde sıralı); çakışmada None."""
    import pyarrow.compute as pc

    ranked = []
    for part in parts:
        if part.num_rows:
            mm = pc.min_max(part["bin_start"])
            ranked.append((mm["min"].value, mm["max"].value, part))
    if not ranked:
        return parts[0]
    ranked.sort(key=lambda r: r[0])
    if any(cur[0] <= prev[1] for prev, cur in pairwise(ranked)):
        return None
    return pa.concat_tables([part for _, _, part in ranked])


def _sql_literal(value: str) -> str:
    return value.replace("'", "''")


def _sql_list(items: list[str]) -> str:
    return "[" + ", ".join("'" + _sql_literal(i) + "'" for i in items) + "]"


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
    *,
    memory_limit: str | None = None,
    spill_dir: str | Path | None = None,
    merge: bool = False,
) -> dict:
    """Yerel arşiv kopyasından [start_day, end_day] (UTC günleri, dahil) aralığını özetle.

    merge=True: depoda olan gün yeni satırlarla birleştirilir (BinStore.merge_day; mevcut satır kalır).
    Kısmi bir kaynağın tam günü kısaltmaması için backfill fetcher'ları bunu kullanır."""
    archive_root = Path(archive_root)
    stats = {"days_written": 0, "days_skipped": 0, "days_missing": 0, "rows": 0, "rows_added": 0,
             "missing_hours": {}}
    for day in _iter_days(start_day, end_day):
        if store.has_day(day) and not (overwrite or merge):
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
        table = aggregate_files(files, bin_minutes, threads, memory_limit=memory_limit, spill_dir=spill_dir)
        if merge:
            stats["rows_added"] += store.merge_day(day, table)
        else:
            store.write_day(day, table)
            stats["rows_added"] += table.num_rows
        stats["days_written"] += 1
        stats["rows"] += table.num_rows
        logger.info(
            "ingest: %s → %d bin satırı (%d saat dosyası%s)",
            day, table.num_rows, len(files),
            f", eksik saatler: {missing}" if missing else "",
        )
    return stats


# ── B2 (rclone) ────────────────────────────────────────────────────────────────

def rclone_copy_days(archive_settings, dest_root: Path, days: list[date], transfers: int = 8) -> None:
    """Verilen günlerin ham arşiv dosyalarını indirme remote'undan dest_root altına kopyala."""
    from src.infrastructure.rclone import (
        DOWNLOAD_TIMEOUT_PER_DAY_SECONDS,
        RcloneError,
        download_remote,
        rclone_base,
        with_hint,
    )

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
        remote = download_remote(archive_settings)
        cmd = rclone_base(
            archive_settings, "--transfers", str(transfers), "--checkers", str(transfers * 2), "--fast-list",
        ) + [
            "copy",
            f"{remote}/{TABLE}",
            str(dest_root / TABLE),
            "--filter-from", filter_file,
        ]
        logger.info("rclone: %d gün indiriliyor (%s) → %s", len(days), remote, dest_root)
        timeout = DOWNLOAD_TIMEOUT_PER_DAY_SECONDS * len(days)
        # stderr yakalanır: hata sınıfı (kota / yetki / ağ) devre kesicinin ve alarmın kararını belirler.
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise RcloneError(f"rclone copy zaman aşımı ({timeout} sn): {remote}/{TABLE}") from exc
        if proc.returncode != 0:
            tail = " | ".join(ln for ln in proc.stderr.strip().splitlines()[-3:] if ln.strip())[-600:]
            raise RcloneError(with_hint(f"rclone copy başarısız (exit {proc.returncode}): {tail}", proc.stderr),
                              proc.returncode, proc.stderr)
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
    *,
    memory_limit: str | None = None,
    merge: bool = False,
) -> dict:
    """Her günü B2'den geçici klasöre indir, özetle, ham dosyaları sil (disk dostu).
    merge: ingest_local'daki gibi."""
    stats = {"days_written": 0, "days_skipped": 0, "days_missing": 0, "rows": 0, "rows_added": 0,
             "missing_hours": {}}
    base_tmp = Path(tmp_dir) if tmp_dir else Path(tempfile.gettempdir()) / "segfc_ingest"
    for day in _iter_days(start_day, end_day):
        if store.has_day(day) and not (overwrite or merge):
            stats["days_skipped"] += 1
            continue
        work = base_tmp / day.isoformat()
        try:
            rclone_copy_days(archive_settings, work, [day])
            s = ingest_local(
                work, store, day, day, bin_minutes, overwrite=not merge, threads=threads,
                memory_limit=memory_limit, spill_dir=work / "duckdb_spill", merge=merge,
            )
            for k in ("days_written", "days_missing", "rows", "rows_added"):
                stats[k] += s[k]
            stats["missing_hours"].update(s["missing_hours"])
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return stats
