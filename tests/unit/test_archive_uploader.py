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


# ── Tek dosya yüklemesi: upload remote'unda tek nesneye dokunan işlem yok (BTK, 2026-12-18) ─────────

B2_DIR = "b2:traffic-archive/daily_manifests"


def _listing_of(path: Path, sha1: str | None = None) -> dict:
    from src.infrastructure.rclone import RemoteFile
    from src.scripts.archive.checksum import sha1_file

    return {path.name: RemoteFile(path.name, path.stat().st_size, sha1 or sha1_file(path))}


async def test_upload_file_sends_a_folder_never_a_single_file_source(tmp_path: Path, monkeypatch) -> None:
    from src.scripts.archive import uploader

    local = tmp_path / "2026-12-17.json"
    local.write_text('{"status": "complete"}')
    seen: list[tuple[list[str], list[str]]] = []

    async def fake_run(cmd, timeout):
        source = Path(cmd[cmd.index("copy") + 1])
        assert source.is_dir(), f"kaynak klasör olmalı: {source}"
        seen.append((cmd, sorted(p.name for p in source.iterdir())))

    monkeypatch.setattr(uploader, "_run", fake_run)
    monkeypatch.setattr(uploader, "list_files", lambda settings, remote_dir, **kw: _listing_of(local))
    await uploader.upload_file(local, B2_DIR, _settings(tmp_path))

    [(cmd, staged)] = seen
    assert staged == [local.name]
    assert cmd[cmd.index("copy") + 2] == B2_DIR
    assert "copyto" not in cmd and str(local) not in cmd
    assert not Path(cmd[cmd.index("copy") + 1]).exists()


async def test_upload_file_fails_when_listing_does_not_match(tmp_path: Path, monkeypatch) -> None:
    from src.scripts.archive import uploader

    local = tmp_path / "2026-12-17.json"
    local.write_text("{}")

    async def fake_run(cmd, timeout):
        return None

    monkeypatch.setattr(uploader, "_run", fake_run)
    monkeypatch.setattr(uploader, "list_files", lambda settings, remote_dir, **kw: _listing_of(local, "0" * 40))
    with pytest.raises(RuntimeError, match="B2 doğrulama başarısız"):
        await uploader.upload_file(local, B2_DIR, _settings(tmp_path))


SINGLE_OBJECT_OPS = {"cat_file", "copy_file"}


def _single_object_uses(path: Path) -> list[tuple[str, bool]]:
    """(fonksiyon adı, kaynağında download_remote( var mı) — cat_file/copy_file'a dokunan her fonksiyon."""
    import ast

    source = path.read_text(encoding="utf-8")
    out = []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or fn.name in SINGLE_OBJECT_OPS:
            continue
        uses = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        if uses & SINGLE_OBJECT_OPS:
            out.append((fn.name, "download_remote(" in (ast.get_source_segment(source, fn) or "")))
    return out


def test_single_object_rclone_reads_only_go_to_the_download_remote() -> None:
    import ast

    src = Path(__file__).resolve().parents[2] / "src"
    uses = {f"{p.relative_to(src)}:{name}": ok for p in src.rglob("*.py") for name, ok in _single_object_uses(p)}
    assert uses, "tarama hiçbir çağrı bulamadı"
    assert [k for k, ok in uses.items() if not ok] == []

    rclone_py = src / "infrastructure" / "rclone.py"
    tree = ast.parse(rclone_py.read_text(encoding="utf-8"))
    owners = {
        fn.name
        for fn in ast.walk(tree)
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        for n in ast.walk(fn)
        if isinstance(n, ast.Constant) and n.value in ("cat", "copyto")
    }
    assert owners == {"cat_file", "copy_file"}
    for p in src.rglob("*.py"):
        if p != rclone_py:
            assert '"copyto"' not in p.read_text(encoding="utf-8"), p
