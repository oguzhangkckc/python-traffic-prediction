"""archive_one_hour: yerel kopyayı yeniden kullanma, boş export koruması, gerçek doğrulama (yerel rclone)."""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from config.settings import ArchiveSettings
from src.scripts.archive import config as arc_cfg
from src.scripts.archive import pipeline
from src.scripts.archive.checksum import sha256_file

RCLONE = shutil.which("rclone")
pytestmark = pytest.mark.skipif(RCLONE is None, reason="rclone kurulu değil")

HOUR = datetime(2026, 11, 13, 11, 0, tzinfo=timezone.utc)
TABLE = "segment_traffic"


def _settings(tmp_path: Path) -> ArchiveSettings:
    config = tmp_path / "rclone.conf"
    config.touch()
    return ArchiveSettings(
        _env_file=None, local_dir=tmp_path / "exports", b2_remote=str(tmp_path / "remote"),
        rclone_bin=RCLONE or "rclone", rclone_config=str(config), rclone_timeout_seconds=30,
    )


@pytest.fixture
def exports(monkeypatch):
    calls: list[datetime] = []

    async def fake_export(session, hour_bucket, dest_path, row_group_size, compression):
        calls.append(hour_bucket)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(b"parquet " + hour_bucket.isoformat().encode())
        return SimpleNamespace(row_count=1200, file_size_bytes=dest_path.stat().st_size)

    monkeypatch.setattr(pipeline, "export_segment_traffic", fake_export)
    return calls


def _remote_dir(settings: ArchiveSettings) -> Path:
    return Path(arc_cfg.b2_dir_for(settings, TABLE, HOUR))


def _write_local(settings: ArchiveSettings, content: bytes = b"yerel kopya") -> Path:
    path = arc_cfg.local_parquet_path(settings, TABLE, HOUR)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


async def test_fresh_hour_is_exported_uploaded_verified_and_local_copy_kept(tmp_path, fake_archive, exports):
    settings = _settings(tmp_path)
    fake_archive.data_hours.add(HOUR)
    await pipeline.archive_one_hour(fake_archive.session(), settings, HOUR)

    assert exports == [HOUR]
    assert fake_archive.status(HOUR) == "verified"
    local = arc_cfg.local_parquet_path(settings, TABLE, HOUR)
    assert local.exists()
    remote = _remote_dir(settings)
    assert sorted(p.name for p in remote.iterdir()) == [
        "manifest.json", local.name, local.name + ".sha256",
    ]
    assert fake_archive.rows[HOUR].sha256 == sha256_file(local)


async def test_retry_reuses_valid_local_copy_without_reexport(tmp_path, fake_archive, exports):
    settings = _settings(tmp_path)
    local = _write_local(settings)
    fake_archive.add_row(HOUR, "failed", retry_count=40, sha256=sha256_file(local), row_count=1180,
                         file_size_bytes=local.stat().st_size)
    await pipeline.archive_one_hour(fake_archive.session(), settings, HOUR)

    assert exports == []
    assert fake_archive.status(HOUR) == "verified"
    assert (_remote_dir(settings) / local.name).read_bytes() == b"yerel kopya"
    assert local.with_suffix(".parquet.sha256").exists()


async def test_hour_without_rows_or_local_copy_is_not_exported_empty(tmp_path, fake_archive, exports):
    settings = _settings(tmp_path)
    fake_archive.add_row(HOUR, "failed", retry_count=3, sha256="ab" * 32, row_count=1180)
    with pytest.raises(pipeline.SourceMissingError):
        await pipeline.archive_one_hour(fake_archive.session(), settings, HOUR)

    assert exports == []
    assert fake_archive.status(HOUR) == "failed" and fake_archive.rows[HOUR].retry_count == 4
    assert not arc_cfg.local_parquet_path(settings, TABLE, HOUR).exists()
    assert not _remote_dir(settings).exists()


async def test_mismatching_local_copy_is_not_used(tmp_path, fake_archive, exports):
    settings = _settings(tmp_path)
    local = _write_local(settings, b"bozuk")
    fake_archive.add_row(HOUR, "failed", retry_count=1, sha256="cd" * 32, row_count=1180)
    with pytest.raises(pipeline.SourceMissingError):
        await pipeline.archive_one_hour(fake_archive.session(), settings, HOUR)
    assert local.read_bytes() == b"bozuk"


async def test_upload_failure_keeps_local_copy(tmp_path, fake_archive, exports, monkeypatch):
    settings = _settings(tmp_path)
    fake_archive.data_hours.add(HOUR)

    async def broken_upload(local_dir, b2_dir, settings):
        raise RuntimeError("rclone upload_dir başarısız")

    monkeypatch.setattr(pipeline, "upload_dir", broken_upload)
    with pytest.raises(RuntimeError):
        await pipeline.archive_one_hour(fake_archive.session(), settings, HOUR)
    assert fake_archive.status(HOUR) == "failed"
    assert arc_cfg.local_parquet_path(settings, TABLE, HOUR).exists()


async def test_verify_detects_remote_content_mismatch(tmp_path, fake_archive, exports, monkeypatch):
    settings = _settings(tmp_path)
    fake_archive.data_hours.add(HOUR)

    async def corrupting_upload(local_dir, b2_dir, settings):
        remote = Path(b2_dir)
        remote.mkdir(parents=True)
        for f in Path(local_dir).iterdir():
            data = f.read_bytes()
            (remote / f.name).write_bytes(data[:-1] + b"X" if f.suffix == ".parquet" else data)

    monkeypatch.setattr(pipeline, "upload_dir", corrupting_upload)
    with pytest.raises(RuntimeError, match="B2 doğrulama başarısız"):
        await pipeline.archive_one_hour(fake_archive.session(), settings, HOUR)
    assert fake_archive.status(HOUR) == "failed"
    assert arc_cfg.local_parquet_path(settings, TABLE, HOUR).exists()


async def test_finished_hours_are_skipped(tmp_path, fake_archive, exports):
    settings = _settings(tmp_path)
    for status in ("verified", "cleaned", "lost"):
        fake_archive.add_row(HOUR, status)
        await pipeline.archive_one_hour(fake_archive.session(), settings, HOUR)
        assert fake_archive.status(HOUR) == status
    assert exports == []


def test_remote_match_requires_size_and_sha1(tmp_path):
    from src.infrastructure.rclone import RemoteFile
    from src.scripts.archive.checksum import sha1_file
    from src.scripts.archive.uploader import remote_matches_local

    local = tmp_path / "x.parquet"
    local.write_bytes(b"abcdef")
    sha1 = sha1_file(local)
    assert remote_matches_local(RemoteFile("x.parquet", 6, sha1.upper()), local)
    assert not remote_matches_local(RemoteFile("x.parquet", 6, None), local)
    assert not remote_matches_local(RemoteFile("x.parquet", 7, sha1), local)
    assert not remote_matches_local(RemoteFile("x.parquet", 6, "0" * 40), local)
    assert not remote_matches_local(None, local)
