"""Haftalık tablo yedeği (plan 4.5) ve geri yükleme.

B2 düzeni (yükleme remote'u):
    backups/YYYY-MM-DD/schema.sql (+ .sha256)        pg_dump --schema-only (başvuru; şema migration'lardan kurulur)
    backups/YYYY-MM-DD/<tablo>.parquet (+ .sha256)   tablo başına (archive_state dahil: B2 arşivinin dizini)
    backups/YYYY-MM-DD/manifest.json                 satır sayıları, sha256'lar, alembic sürümü
Yükleme tek `rclone copy`, doğrulama tek listeleme (boyut + B2 SHA-1). Eski yedekler (metadata/…, schema/…)
ve bucket'ın yaşam döngüsü ayarı koddan değişmez.

Geri yükleme (indirme remote'undan; sha256 eşleri doğrulanır, satırlar ON CONFLICT DO NOTHING ile eklenir):
    python -m src.scripts.archive.metadata_backup restore --date 2026-12-20 --dry-run
    python -m src.scripts.archive.metadata_backup restore --date 2026-12-20 [--tables calendar_overrides,…]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

BACKUP_PREFIX = "backups"
MANIFEST = "manifest.json"
SCHEMA_FILE = "schema.sql"
BATCH_ROWS = 50_000
INSERT_ROWS = 5_000
DOWNLOAD_TIMEOUT_SECONDS = 600

# Sıra geri yüklemede de kullanılır: traffic_locations diğerlerinin yabancı anahtar ebeveyni.
TABLES: dict[str, str] = {
    "traffic_locations": "SELECT * FROM traffic_locations ORDER BY id",
    "tunnel_segments": "SELECT * FROM tunnel_segments ORDER BY segment_id",
    "model_registry": "SELECT * FROM model_registry ORDER BY id",
    "calendar_overrides": "SELECT * FROM calendar_overrides ORDER BY date",
    "weather_data": "SELECT * FROM weather_data ORDER BY time, location_id",
    "traffic_measurements": (
        "SELECT * FROM traffic_measurements WHERE source = 'tkm_segment' ORDER BY time, location_id"
    ),
    # B2 arşivinin dizini (saat başına bir satır: durum, sha256, satır sayısı). Geri yüklemede yalnız eksik
    # saatler eklenir; yeni DB'de kurtarma ve geri yükleme tatbikatı eski saatleri yeniden tanır.
    "archive_state": "SELECT * FROM archive_state ORDER BY table_name, hour_bucket",
}
MAPPING_COLUMNS = ("segment_ids", "segment_bearing", "mapping_updated_at")


def backup_dir(remote: str, day: date) -> str:
    return f"{remote}/{BACKUP_PREFIX}/{day.isoformat()}"


def _cell(value: Any) -> Any:
    # JSONB (dict / dict listesi) metin olarak saklanır: satırlar arasında anahtar ya da tip değişse de
    # parquet şeması bozulmaz; geri yüklemede json/jsonb kolonlarında çözülür.
    if isinstance(value, dict) or (isinstance(value, list) and any(isinstance(v, dict) for v in value)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return value


async def export_table(session: Any, sql: str, path: Path, *, batch_rows: int = BATCH_ROWS) -> int:
    """Sorgu sonucunu parquet'e yazar (batch'ler halinde okunur). Satır sayısını döner."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    from sqlalchemy import text

    result = await session.stream(text(sql))
    columns = list(result.keys())
    parts: list[pa.Table] = []
    async for rows in result.partitions(batch_rows):
        parts.append(pa.Table.from_pylist([{c: _cell(v) for c, v in zip(columns, r, strict=True)} for r in rows]))
    if parts:
        table = pa.concat_tables(parts, promote_options="default").select(columns)
    else:
        table = pa.table({c: pa.array([], pa.null()) for c in columns})
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path, compression="zstd")
    return table.num_rows


def dump_schema(db: Any, dest: Path) -> None:
    subprocess.run(
        ["pg_dump", f"--host={db.host}", f"--port={db.port}", f"--username={db.user}", f"--dbname={db.name}",
         "--schema-only", "--no-owner", "--no-acl", f"--file={dest}"],
        capture_output=True, text=True, timeout=120, check=True, env={**os.environ, "PGPASSWORD": db.password},
    )


@dataclass
class BackupReport:
    day: date
    remote_dir: str = ""
    files: dict[str, dict[str, Any]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {"day": self.day.isoformat(), "remote_dir": self.remote_dir, "ok": self.ok,
                "rows": {k: v.get("rows") for k, v in self.files.items() if "rows" in v},
                "bytes": sum(v.get("size_bytes", 0) for v in self.files.values()), "errors": self.errors}


async def build_backup(session_factory: Any, db_settings: Any, staging: Path, day: date) -> BackupReport:
    """Şema + tabloları staging'e yazar, her dosyaya .sha256 eşi ve manifest.json ekler."""
    from sqlalchemy import text

    from src.scripts.archive.checksum import sha256_file, write_sha256_sidecar

    report = BackupReport(day)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        await asyncio.to_thread(dump_schema, db_settings, staging / SCHEMA_FILE)
        report.files[SCHEMA_FILE] = {}
    except Exception as exc:
        stderr = getattr(exc, "stderr", "") or ""
        report.errors.append(f"şema: {type(exc).__name__}: {str(stderr).strip()[-200:] or exc}")
    for table, sql in TABLES.items():
        name = f"{table}.parquet"
        try:
            async with session_factory() as session:
                rows = await export_table(session, sql, staging / name)
            report.files[name] = {"rows": rows}
        except Exception as exc:
            report.errors.append(f"{table}: {type(exc).__name__}: {exc}")
            logger.exception("backup_schema_metadata: %s yazılamadı", table)
    alembic = None
    try:
        async with session_factory() as session:
            alembic = await session.scalar(text("SELECT version_num FROM alembic_version"))
    except Exception as exc:
        logger.warning("backup_schema_metadata: alembic sürümü okunamadı: %s", type(exc).__name__)
    for name, info in report.files.items():
        path = staging / name
        info["sha256"] = sha256_file(path)
        info["size_bytes"] = path.stat().st_size
        write_sha256_sidecar(path)
    (staging / MANIFEST).write_text(json.dumps({
        "day": day.isoformat(), "created_at": datetime.now(timezone.utc).isoformat(), "alembic_version": alembic,
        "files": report.files, "errors": report.errors,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


async def upload_backup(staging: Path, remote_dir: str, archive_settings: Any) -> list[str]:
    """Tek yükleme + tek listeleme; listelemeden boyut + SHA-1 tutmayan dosyaların listesi."""
    from src.infrastructure.rclone import list_files
    from src.scripts.archive.uploader import remote_matches_local, upload_dir

    await upload_dir(staging, remote_dir, archive_settings)
    remote = await asyncio.to_thread(list_files, archive_settings, remote_dir)
    return sorted(p.name for p in staging.iterdir() if p.is_file() and not remote_matches_local(remote.get(p.name), p))


async def run_backup(session_factory: Any, settings: Any, day: date) -> BackupReport:
    with tempfile.TemporaryDirectory(prefix="metadata_backup_") as tmp:
        staging = Path(tmp) / day.isoformat()
        report = await build_backup(session_factory, settings.db, staging, day)
        report.remote_dir = backup_dir(settings.archive.b2_remote, day)
        try:
            bad = await upload_backup(staging, report.remote_dir, settings.archive)
        except Exception as exc:
            report.errors.append(f"yükleme: {exc}")
            return report
        if bad:
            report.errors.append("B2 doğrulama başarısız (boyut/SHA-1): " + ", ".join(bad))
    return report


# ── Geri yükleme ──────────────────────────────────────────────────────────────


@dataclass
class RestoreResult:
    table: str
    file_rows: int
    before: int | None = None
    after: int | None = None
    mappings_updated: int = 0
    error: str | None = None

    def line(self, dry_run: bool) -> str:
        if self.error:
            return f"{self.table}: HATA — {self.error}"
        if dry_run:
            return f"{self.table}: yedekte {self.file_rows} satır, DB'de şu an {self.before}"
        mapped = f", {self.mappings_updated} eşleme güncellendi" if self.mappings_updated else ""
        return f"{self.table}: yedekte {self.file_rows} satır, DB {self.before} → {self.after}{mapped}"


def verify_local_backup(src: Path) -> tuple[dict[str, Any], list[str]]:
    """manifest.json + her dosyanın .sha256 eşi ve parquet satır sayısı."""
    import pyarrow.parquet as pq

    from src.scripts.archive.checksum import read_checksum, sha256_file

    manifest_path = src / MANIFEST
    if not manifest_path.exists():
        return {}, [f"{MANIFEST} yok: {src}"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    problems = []
    for name, info in manifest.get("files", {}).items():
        path, sidecar = src / name, src / f"{name}.sha256"
        if not path.exists() or not sidecar.exists():
            problems.append(f"{name}: dosya ya da .sha256 eşi yok")
            continue
        digest = sha256_file(path)
        if digest != read_checksum(sidecar.read_text(encoding="utf-8")) or digest != info.get("sha256"):
            problems.append(f"{name}: sha256 tutmuyor")
        elif name.endswith(".parquet") and pq.ParquetFile(path).metadata.num_rows != info.get("rows"):
            problems.append(f"{name}: satır sayısı manifest'le aynı değil")
    return manifest, problems


async def _db_columns(session: Any, table: str) -> dict[str, str]:
    from sqlalchemy import text

    rows = (await session.execute(text(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = :t"
    ), {"t": table})).all()
    return {r[0]: r[1] for r in rows}


def _insert_sql(table: str, columns: list[str]) -> str:
    cols = ", ".join(f'"{c}"' for c in columns)
    params = ", ".join(f":p{i}" for i in range(len(columns)))
    sql = f'INSERT INTO "{table}" ({cols}) VALUES ({params})'
    if table == "traffic_locations" and all(c in columns for c in MAPPING_COLUMNS):
        # Migration'ların yazdığı satırlar varsa, yedekteki daha yeni eşleme (sync_location_segments) korunur.
        sets = ", ".join(f'"{c}" = EXCLUDED."{c}"' for c in MAPPING_COLUMNS)
        return (f'{sql} ON CONFLICT ("code") DO UPDATE SET {sets} WHERE EXCLUDED."mapping_updated_at" IS NOT NULL '
                f'AND ("traffic_locations"."mapping_updated_at" IS NULL '
                f'OR EXCLUDED."mapping_updated_at" > "traffic_locations"."mapping_updated_at") RETURNING (xmax <> 0)')
    return f"{sql} ON CONFLICT DO NOTHING"


def _json_text(value: Any) -> str | None:
    # SQLAlchemy'nin asyncpg json/jsonb codec'i yazmada JSON metni bekler (dict değil).
    if value is None:
        return None
    if isinstance(value, str):
        try:
            json.loads(value)
            return value
        except ValueError:
            pass
    return json.dumps(value, ensure_ascii=False)


async def _count(session: Any, table: str) -> int:
    from sqlalchemy import text

    return int(await session.scalar(text(f"SELECT count(*) FROM ({TABLES[table]}) AS t")))


async def restore_table(session: Any, table: str, path: Path, *, dry_run: bool) -> RestoreResult:
    """Parquet'teki satırları tabloya ekler (var olanlara dokunmaz). Commit çağırana aittir."""
    import pyarrow.parquet as pq
    from sqlalchemy import text

    data = pq.read_table(path)
    result = RestoreResult(table, data.num_rows, before=await _count(session, table))
    db_cols = await _db_columns(session, table)
    extra = [c for c in data.column_names if c not in db_cols]
    if extra:
        result.error = f"DB'de olmayan kolonlar {extra}: önce python -m src.scripts.migrate"
        return result
    if dry_run or data.num_rows == 0:
        result.after = result.before
        return result
    columns = data.column_names
    json_cols = {c for c in columns if db_cols[c] in ("json", "jsonb")}
    sql = text(_insert_sql(table, columns))
    upsert = "RETURNING" in sql.text
    for offset in range(0, data.num_rows, INSERT_ROWS):
        batch = []
        for row in data.slice(offset, INSERT_ROWS).to_pylist():
            values = [_json_text(row[c]) if c in json_cols else row[c] for c in columns]
            batch.append({f"p{i}": v for i, v in enumerate(values)})
        if upsert:
            for params in batch:
                updated = (await session.execute(sql, params)).scalar()
                result.mappings_updated += bool(updated)
        else:
            await session.execute(sql, batch)
    if "id" in columns:
        await session.execute(text(
            f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), max_id) "
            f"FROM (SELECT max(id) AS max_id FROM \"{table}\") m "
            f"WHERE max_id IS NOT NULL AND pg_get_serial_sequence('{table}', 'id') IS NOT NULL"
        ))
    result.after = await _count(session, table)
    return result


async def location_id_conflicts(session: Any, path: Path) -> list[str]:
    """Yedekteki (id, code) çiftleri DB'dekiyle çelişiyor mu? location_id kolonları id'ye bağlı."""
    import pyarrow.parquet as pq
    from sqlalchemy import text

    backup = {r["code"]: r["id"] for r in pq.read_table(path, columns=["id", "code"]).to_pylist()}
    db = {code: id_ for id_, code in (await session.execute(text("SELECT id, code FROM traffic_locations"))).all()}
    by_id = {id_: code for code, id_ in db.items()}
    problems = []
    for code, id_ in sorted(backup.items()):
        if code in db and db[code] != id_:
            problems.append(f"traffic_locations {code}: yedekte id {id_}, DB'de {db[code]}")
        elif code not in db and id_ in by_id:
            problems.append(f"traffic_locations id {id_}: yedekte {code}, DB'de {by_id[id_]}")
    return problems


async def run_restore(
    session_factory: Any, src: Path, tables: list[str], *, dry_run: bool
) -> tuple[dict[str, Any], list[RestoreResult], list[str]]:
    manifest, problems = await asyncio.to_thread(verify_local_backup, src)
    if problems:
        return manifest, [], problems
    locations = src / "traffic_locations.parquet"
    if locations.exists():
        async with session_factory() as session:
            problems = await location_id_conflicts(session, locations)
        if problems:
            return manifest, [], problems + ["location_id'ler yanlış lokasyona bağlanırdı; hiçbir tablo yazılmadı"]
    results = []
    for table in [t for t in TABLES if t in tables]:
        path = src / f"{table}.parquet"
        if not path.exists():
            results.append(RestoreResult(table, 0, error="yedekte yok"))
            continue
        async with session_factory() as session:
            res = await restore_table(session, table, path, dry_run=dry_run)
            if not dry_run and res.error is None:
                await session.commit()
        results.append(res)
    return manifest, results, []


async def _restore_main(args: argparse.Namespace) -> int:
    from sqlalchemy import text

    from config.settings import get_settings
    from src.infrastructure.database.connection import AsyncSessionLocal
    from src.infrastructure.rclone import copy_dir, download_remote

    settings = get_settings()
    tables = [t.strip() for t in args.tables.split(",")] if args.tables else list(TABLES)
    unknown = [t for t in tables if t not in TABLES]
    if unknown:
        print(f"bilinmeyen tablo: {unknown}; seçenekler: {', '.join(TABLES)}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="metadata_restore_") as tmp:
        src = Path(args.src) if args.src else Path(tmp)
        if not args.src:
            remote = backup_dir(download_remote(settings.archive), args.date)
            print(f"indiriliyor: {remote} → {src}")
            await asyncio.to_thread(copy_dir, settings.archive, remote, src, timeout=DOWNLOAD_TIMEOUT_SECONDS)
        manifest, results, problems = await run_restore(AsyncSessionLocal, src, tables, dry_run=args.dry_run)
        if problems:
            print("yedek doğrulanamadı, hiçbir şey yazılmadı:\n  " + "\n  ".join(problems), file=sys.stderr)
            return 1
        async with AsyncSessionLocal() as session:
            current = await session.scalar(text("SELECT version_num FROM alembic_version"))
        print(f"yedek {manifest.get('day')} (alembic {manifest.get('alembic_version')}), DB alembic {current}"
              + (" — dry-run, hiçbir şey yazılmadı" if args.dry_run else ""))
        for res in results:
            print("  " + res.line(args.dry_run))
    return 1 if any(r.error for r in results) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.scripts.archive.metadata_backup")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("restore", help="haftalık yedeği DB'ye geri yükle (var olan satırlara dokunmaz)")
    sp.add_argument("--date", required=True, type=date.fromisoformat, help="yedek günü (YYYY-MM-DD)")
    sp.add_argument("--tables", default=None, help=f"virgülle; varsayılan hepsi: {','.join(TABLES)}")
    sp.add_argument("--src", default=None, help="önceden indirilmiş klasör (yoksa indirme remote'undan)")
    sp.add_argument("--dry-run", action="store_true", help="yalnız doğrula ve say")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    return asyncio.run(_restore_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
