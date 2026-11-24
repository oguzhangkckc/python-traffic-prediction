import os
import shutil
from pathlib import Path

import pytest

from config.settings import ArchiveSettings
from src.scripts.archive.uploader import _rclone_base, upload_dir

RCLONE = shutil.which("rclone")
PROD_EXTRA_ARGS = "--low-level-retries 3 --no-update-modtime"


def _settings(tmp_path: Path, extra_args: str = "") -> ArchiveSettings:
    config = tmp_path / "rclone.conf"
    config.touch()
    return ArchiveSettings(
        _env_file=None,
        rclone_bin=RCLONE or "rclone",
        rclone_config=str(config),
        rclone_extra_args=extra_args,
        rclone_timeout_seconds=30,
    )


def _flag_value(cmd: list[str], flag: str) -> str:
    return cmd[cmd.index(flag) + 1]


def test_base_args_fail_fast_and_skip_modtime_updates(tmp_path: Path) -> None:
    cmd = _rclone_base(_settings(tmp_path))

    assert _flag_value(cmd, "--low-level-retries") == "3"
    assert "--no-update-modtime" in cmd


def test_extra_args_come_last_so_env_can_override(tmp_path: Path) -> None:
    cmd = _rclone_base(_settings(tmp_path, "--low-level-retries 7"))

    assert cmd[-2:] == ["--low-level-retries", "7"]


@pytest.mark.skipif(RCLONE is None, reason="rclone not installed")
@pytest.mark.parametrize("extra_args", ["", PROD_EXTRA_ARGS], ids=["defaults", "prod-env"])
async def test_reexported_identical_hour_does_not_touch_remote_modtime(
    tmp_path: Path, extra_args: str
) -> None:
    export = tmp_path / "export"
    remote = tmp_path / "remote"
    export.mkdir()
    parquet = export / "segment_traffic_2026-11-14_11.parquet"
    parquet.write_bytes(b"identical bytes on every export")
    settings = _settings(tmp_path, extra_args)

    await upload_dir(export, str(remote), settings)
    uploaded = remote / parquet.name
    first_mtime = uploaded.stat().st_mtime

    reexported_at = first_mtime + 3600
    os.utime(parquet, (reexported_at, reexported_at))
    await upload_dir(export, str(remote), settings)

    assert uploaded.stat().st_mtime == first_mtime
