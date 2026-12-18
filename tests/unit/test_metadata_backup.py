"""Haftalık tablo yedeği (plan 4.5): hücre dönüşümü, yerel yedeğin doğrulanması, yükleme + listeleme doğrulaması."""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from config.settings import ArchiveSettings
from src.scripts.archive import metadata_backup as mb
from src.scripts.archive.checksum import read_checksum, sha256_file, write_sha256_sidecar

RCLONE = shutil.which("rclone")
DAY = date(2026, 12, 20)


def test_cell_keeps_jsonb_as_text_and_leaves_arrays_alone():
    assert json.loads(mb._cell({"rmse": 8.02, "r2": 0.93})) == {"rmse": 8.02, "r2": 0.93}
    assert json.loads(mb._cell([{"a": 1}, {"b": 2}])) == [{"a": 1}, {"b": 2}]
    assert mb._cell([3051, 3052]) == [3051, 3052]
    assert mb._cell(None) is None and mb._cell("x") == "x"


def test_archive_state_is_backed_up_last_and_insert_only():
    assert list(mb.TABLES)[0] == "traffic_locations" and list(mb.TABLES)[-1] == "archive_state"
    assert mb._insert_sql("archive_state", ["table_name", "hour_bucket", "status"]).endswith("ON CONFLICT DO NOTHING")


def test_backup_dir_is_dated():
    assert mb.backup_dir("b2:traffic-archive", DAY) == "b2:traffic-archive/backups/2026-12-20"


def test_insert_sql_never_overwrites_except_newer_location_mapping():
    assert mb._insert_sql("weather_data", ["time", "location_id"]).endswith("ON CONFLICT DO NOTHING")
    sql = mb._insert_sql("traffic_locations", ["id", "code", "segment_ids", "segment_bearing", "mapping_updated_at"])
    assert 'ON CONFLICT ("code") DO UPDATE SET "segment_ids" = EXCLUDED."segment_ids"' in sql
    assert 'EXCLUDED."mapping_updated_at" > "traffic_locations"."mapping_updated_at"' in sql
    assert "lat" not in sql.split("DO UPDATE")[1]
    assert mb._insert_sql("traffic_locations", ["id", "code"]).endswith("ON CONFLICT DO NOTHING")


def _staged(tmp_path: Path) -> Path:
    src = tmp_path / DAY.isoformat()
    src.mkdir()
    files = {}
    for name, rows in (("calendar_overrides.parquet", 3), ("model_registry.parquet", 2)):
        path = src / name
        pq.write_table(pa.table({"x": list(range(rows))}), path)
        write_sha256_sidecar(path)
        files[name] = {"rows": rows, "sha256": sha256_file(path), "size_bytes": path.stat().st_size}
    schema = src / mb.SCHEMA_FILE
    schema.write_text("CREATE TABLE x ();\n")
    write_sha256_sidecar(schema)
    files[mb.SCHEMA_FILE] = {"sha256": sha256_file(schema), "size_bytes": schema.stat().st_size}
    (src / mb.MANIFEST).write_text(json.dumps({"day": DAY.isoformat(), "alembic_version": "0019", "files": files}))
    return src


def test_sidecar_format_matches_archive_checksums(tmp_path):
    src = _staged(tmp_path)
    sidecar = (src / "model_registry.parquet.sha256").read_text()
    assert sidecar.endswith("  model_registry.parquet\n") or sidecar.endswith("  model_registry.parquet")
    assert read_checksum(sidecar) == sha256_file(src / "model_registry.parquet")


def test_verify_local_backup_accepts_intact_copy_and_reports_each_problem(tmp_path):
    src = _staged(tmp_path)
    manifest, problems = mb.verify_local_backup(src)
    assert problems == [] and manifest["alembic_version"] == "0019"

    pq.write_table(pa.table({"x": [9, 9, 9]}), src / "calendar_overrides.parquet")
    (src / "model_registry.parquet.sha256").unlink()
    _, problems = mb.verify_local_backup(src)
    assert problems == ["calendar_overrides.parquet: sha256 tutmuyor",
                        "model_registry.parquet: dosya ya da .sha256 eşi yok"]

    assert mb.verify_local_backup(tmp_path / "yok")[1] == [f"manifest.json yok: {tmp_path / 'yok'}"]


def test_verify_local_backup_checks_row_count_against_manifest(tmp_path):
    src = _staged(tmp_path)
    manifest = json.loads((src / mb.MANIFEST).read_text())
    manifest["files"]["calendar_overrides.parquet"]["rows"] = 4
    (src / mb.MANIFEST).write_text(json.dumps(manifest))
    assert mb.verify_local_backup(src)[1] == ["calendar_overrides.parquet: satır sayısı manifest'le aynı değil"]


@pytest.mark.skipif(RCLONE is None, reason="rclone kurulu değil")
async def test_upload_backup_uses_one_copy_and_verifies_from_listing(tmp_path, monkeypatch):
    from src.scripts.archive import uploader

    config = tmp_path / "rclone.conf"
    config.touch()
    settings = ArchiveSettings(_env_file=None, b2_remote=str(tmp_path / "remote"), rclone_bin=RCLONE,
                               rclone_config=str(config), rclone_timeout_seconds=30)
    src = _staged(tmp_path)
    remote_dir = mb.backup_dir(settings.b2_remote, DAY)
    calls = []
    real_upload_dir = uploader.upload_dir

    async def counting_upload_dir(local_dir, b2_dir, s):
        calls.append(b2_dir)
        await real_upload_dir(local_dir, b2_dir, s)

    monkeypatch.setattr(uploader, "upload_dir", counting_upload_dir)
    assert await mb.upload_backup(src, remote_dir, settings) == []
    assert calls == [remote_dir]
    uploaded = sorted(p.name for p in Path(remote_dir).iterdir())
    assert uploaded == sorted(p.name for p in src.iterdir())

    # Uzaktaki kopya bozulursa listeleme doğrulaması yakalar.
    (Path(remote_dir) / "model_registry.parquet").write_bytes(b"bozuk")
    monkeypatch.setattr(uploader, "upload_dir", lambda *a: _noop())
    assert await mb.upload_backup(src, remote_dir, settings) == ["model_registry.parquet"]


async def _noop() -> None:
    return None


def test_restore_cli_rejects_unknown_tables(capsys):
    assert mb.main(["restore", "--date", "2026-12-20", "--tables", "segment_traffic", "--dry-run"]) == 2
    assert "bilinmeyen tablo" in capsys.readouterr().err
