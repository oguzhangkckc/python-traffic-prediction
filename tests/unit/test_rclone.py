"""Ortak rclone komut tabanı, indirme remote'u ve listeleme yardımcıları (yerel rclone ile)."""

from __future__ import annotations

import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

from config.settings import ArchiveSettings
from src.infrastructure import rclone
from src.scripts.archive.checksum import sha1_file

RCLONE = shutil.which("rclone")
needs_rclone = pytest.mark.skipif(RCLONE is None, reason="rclone kurulu değil")


def _settings(tmp_path: Path, **overrides) -> ArchiveSettings:
    config = tmp_path / "rclone.conf"
    config.touch()
    values = dict(rclone_bin=RCLONE or "rclone", rclone_config=str(config), b2_remote="b2:traffic-archive")
    values.update(overrides)
    return ArchiveSettings(_env_file=None, **values)


def test_base_has_network_flags_then_own_flags_then_env_extras(tmp_path):
    cmd = rclone.rclone_base(
        _settings(tmp_path, rclone_extra_args="--timeout 300s"), "--transfers", "4"
    )
    assert cmd[:3] == [RCLONE or "rclone", "--config", str(tmp_path / "rclone.conf")]
    flags = cmd[3:]
    assert flags[: len(rclone.NETWORK_FLAGS)] == list(rclone.NETWORK_FLAGS)
    for flag, value in (("--contimeout", "15s"), ("--timeout", "120s"), ("--low-level-retries", "3"),
                        ("--retries", "3")):
        assert flags[flags.index(flag) + 1] == value
    assert "--no-update-modtime" in flags
    assert flags[-4:] == ["--transfers", "4", "--timeout", "300s"]


def test_base_without_config_file(tmp_path):
    assert "--config" not in rclone.rclone_base(_settings(tmp_path, rclone_config=""))


def test_download_remote_falls_back_to_upload_remote(tmp_path):
    assert rclone.download_remote(_settings(tmp_path)) == "b2:traffic-archive"
    assert rclone.download_remote(_settings(tmp_path, download_remote="b2s3:traffic-archive")) == (
        "b2s3:traffic-archive"
    )


def test_ingest_downloads_from_download_remote_with_per_day_timeout(tmp_path, monkeypatch):
    from src.segment_forecast import ingest

    seen = {}

    def fake_run(cmd, capture_output, text, timeout):
        seen["cmd"], seen["timeout"] = cmd, timeout
        seen["filters"] = Path(cmd[cmd.index("--filter-from") + 1]).read_text()
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ingest.subprocess, "run", fake_run)
    settings = _settings(tmp_path, download_remote="b2s3:traffic-archive")
    ingest.rclone_copy_days(settings, tmp_path / "dest", [date(2026, 11, 14), date(2026, 11, 15)], transfers=2)

    cmd = seen["cmd"]
    copy = cmd.index("copy")
    assert cmd[copy + 1] == "b2s3:traffic-archive/segment_traffic"
    assert cmd[: 3 + len(rclone.NETWORK_FLAGS)][3:] == list(rclone.NETWORK_FLAGS)
    assert seen["timeout"] == 2 * rclone.DOWNLOAD_TIMEOUT_PER_DAY_SECONDS <= 2 * 120
    assert "+ /year=2026/month=11/day=14/**" in seen["filters"]
    assert not any("b2:traffic-archive" in part for part in cmd)


@needs_rclone
def test_list_files_returns_sizes_and_sha1_and_empty_for_missing_dir(tmp_path):
    remote = tmp_path / "remote"
    hour_dir = remote / "day=13" / "hour=11"
    hour_dir.mkdir(parents=True)
    parquet = hour_dir / "segment_traffic_2026-11-13_11.parquet"
    parquet.write_bytes(b"x" * 1000)
    settings = _settings(tmp_path)

    files = rclone.list_files(settings, str(remote))
    item = files["day=13/hour=11/segment_traffic_2026-11-13_11.parquet"]
    assert item.size == 1000 and item.sha1 == sha1_file(parquet)
    assert rclone.list_files(settings, str(tmp_path / "yok")) == {}


@needs_rclone
def test_list_files_raises_on_real_errors(tmp_path):
    with pytest.raises(rclone.RcloneError) as exc:
        rclone.list_files(_settings(tmp_path), "tanimsiz:bucket/segment_traffic")
    assert exc.value.returncode not in (0, rclone.EXIT_DIR_NOT_FOUND)


@needs_rclone
def test_list_paths_lists_files_without_hashes_with_fast_list(tmp_path, monkeypatch):
    remote = tmp_path / "remote" / "day=13"
    for h in (11, 12):
        (remote / f"hour={h}").mkdir(parents=True)
        (remote / f"hour={h}" / f"segment_traffic_2026-11-13_{h}.parquet").write_bytes(b"x")
    (remote / "hour=11" / "manifest.json").write_text("{}")
    settings = _settings(tmp_path)
    seen = []
    real_run = rclone.subprocess.run

    def spy(cmd, **kwargs):
        seen.append(cmd)
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(rclone.subprocess, "run", spy)
    assert sorted(rclone.list_paths(settings, str(remote))) == [
        "hour=11/manifest.json", "hour=11/segment_traffic_2026-11-13_11.parquet",
        "hour=12/segment_traffic_2026-11-13_12.parquet"]
    assert "--fast-list" in seen[0] and "--hash" not in seen[0]
    assert rclone.list_paths(settings, str(tmp_path / "yok")) == []
    with pytest.raises(rclone.RcloneError):
        rclone.list_paths(settings, "tanimsiz:bucket/segment_traffic")


def test_list_files_timeout_is_an_error(tmp_path, monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="rclone", timeout=kwargs["timeout"])

    monkeypatch.setattr(rclone.subprocess, "run", slow)
    with pytest.raises(rclone.RcloneError, match="zaman aşımı"):
        rclone.list_files(_settings(tmp_path), "b2:x", timeout=5)


@needs_rclone
def test_cat_file_and_list_top_dirs(tmp_path):
    remote = tmp_path / "remote"
    (remote / "segment_traffic").mkdir(parents=True)
    (remote / "daily_manifests").mkdir()
    (remote / "segment_traffic" / "manifest.json").write_text('{"ok": true}')
    settings = _settings(tmp_path)

    assert rclone.cat_file(settings, str(remote / "segment_traffic" / "manifest.json")) == b'{"ok": true}'
    with pytest.raises(rclone.RcloneError):
        rclone.cat_file(settings, str(remote / "yok.json"))
    assert sorted(rclone.list_top_dirs(settings, str(remote))) == ["daily_manifests", "segment_traffic"]


# ── remote_type (Faz 7.8) ─────────────────────────────────────────────────────

def _remote_settings():
    from types import SimpleNamespace

    return SimpleNamespace(rclone_bin="rclone", rclone_config="/cfg/rclone.conf")


def test_remote_type_reads_listremotes_long(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="b2:   b2 \nb2s3: s3 \n", stderr="")

    monkeypatch.setattr(rclone.subprocess, "run", fake_run)
    s = _remote_settings()
    assert rclone.remote_type(s, "b2:traffic-archive") == "b2"
    assert rclone.remote_type(s, "b2s3:traffic-archive/x") == "s3"
    assert rclone.remote_type(s, "yok:traffic-archive") is None
    assert calls[0] == ["rclone", "--config", "/cfg/rclone.conf", "listremotes", "--long"]


def test_remote_type_connection_string_and_failures(monkeypatch):
    s = _remote_settings()
    assert rclone.remote_type(s, ":s3,provider=Other,endpoint=x:traffic-archive") == "s3"
    assert rclone.remote_type(s, ":b2:traffic-archive") == "b2"
    assert rclone.remote_type(s, "/yerel/klasor") is None

    def failing(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="config yok")

    monkeypatch.setattr(rclone.subprocess, "run", failing)
    assert rclone.remote_type(s, "b2:traffic-archive") is None

    def missing(cmd, **kw):
        raise FileNotFoundError("rclone")

    monkeypatch.setattr(rclone.subprocess, "run", missing)
    assert rclone.remote_type(s, "b2:traffic-archive") is None


def test_remote_type_with_real_rclone(tmp_path):
    from types import SimpleNamespace

    binary = shutil.which("rclone")
    if not binary:
        pytest.skip("rclone kurulu değil")
    cfg = tmp_path / "rclone.conf"
    cfg.write_text("[b2]\ntype = b2\naccount = x\nkey = y\n\n[b2s3]\ntype = s3\nprovider = Other\n")
    s = SimpleNamespace(rclone_bin=binary, rclone_config=str(cfg))
    assert rclone.remote_type(s, "b2:traffic-archive") == "b2"
    assert rclone.remote_type(s, "b2s3:traffic-archive") == "s3"
