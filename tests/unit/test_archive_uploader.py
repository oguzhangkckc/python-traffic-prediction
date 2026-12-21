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


# B2 / arşiv / ingest / backfill yolu: ağa yalnız rclone (subprocess) çıkar, indirme ARCHIVE_DOWNLOAD_REMOTE'tan.
B2_PATH_MODULES = (
    "scripts/archive", "segment_forecast/ingest.py", "segment_forecast/store.py", "infrastructure/rclone.py",
    "services/location_worker.py", "services/location_measurements.py", "services/archive_worker.py",
    "services/b2_download_breaker.py", "services/model_store.py",
)
DIRECT_HTTP_MODULES = (
    "requests", "urllib.request", "urllib3", "http.client", "httpx", "aiohttp", "b2sdk", "boto3", "botocore",
    "fsspec", "s3fs", "pycurl", "ssl", "socket",
)
EXTENSION_CALLS = {"install_extension", "load_extension"}


def _direct_https_uses(path: Path) -> list[str]:
    """Doğrudan HTTP istemcisi importu, http(s)/s3 URL'si, B2 host'u ya da DuckDB httpfs (docstring'ler hariç)."""
    import ast
    import re

    url = re.compile(r"(?i)https?://|s3://|backblazeb2\.com|httpfs")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)
    }
    out = []
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module] + [f"{node.module}.{alias.name}" for alias in node.names]
        for name in names:
            if any(name == m or name.startswith(m + ".") for m in DIRECT_HTTP_MODULES):
                out.append(f"{path.name}:{node.lineno} import {name}")
        if (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
                and url.search(node.value)):
            out.append(f"{path.name}:{node.lineno} {node.value[:60]!r}")
        if isinstance(node, ast.Attribute) and node.attr in EXTENSION_CALLS:
            out.append(f"{path.name}:{node.lineno} .{node.attr}")
    return out


def test_b2_path_modules_have_no_direct_https(tmp_path: Path) -> None:
    src = Path(__file__).resolve().parents[2] / "src"
    files = []
    for rel in B2_PATH_MODULES:
        target = src / rel
        assert target.exists(), rel
        files += sorted(target.rglob("*.py")) if target.is_dir() else [target]
    assert len(files) > 10
    assert [use for f in files for use in _direct_https_uses(f)] == []

    bad = tmp_path / "bad.py"
    bad.write_text(
        "import requests\nfrom urllib.request import urlopen\nimport ssl\n"
        "def f(con):\n"
        "    con.execute('INSTALL httpfs')\n"
        "    con.install_extension('httpfs')\n"
        "    return requests.get(f'https://f003.backblazeb2.com/file/{con}')\n",
        encoding="utf-8",
    )
    found = _direct_https_uses(bad)
    assert {int(use.split(":")[1].split()[0]) for use in found} == {1, 2, 3, 5, 6, 7}, found


def test_duckdb_aggregation_never_autoinstalls_extensions(tmp_path: Path, monkeypatch) -> None:
    import duckdb
    import pyarrow as pa
    import pyarrow.parquet as pq

    from src.segment_forecast.ingest import aggregate_files

    executed: list[str] = []
    real_connect = duckdb.connect

    class Recording:
        def __init__(self, con):
            self._con = con

        def execute(self, sql, *args):
            executed.append(sql)
            return self._con.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._con, name)

    monkeypatch.setattr(duckdb, "connect", lambda *a, **k: Recording(real_connect(*a, **k)))
    path = tmp_path / "segment_traffic_2026-12-18_00.parquet"
    pq.write_table(pa.table({
        "collected_at": pa.array([pa.scalar(1_797_552_000_000_000, pa.timestamp("us", tz="UTC"))] * 2),
        "segment_id": [1, 2], "speed_kmh": [40.0, 50.0], "congestion_class": [2, 3],
    }), path)
    table = aggregate_files([path])
    assert table.num_rows == 2
    assert executed[:2] == ["SET autoinstall_known_extensions=false", "SET autoload_known_extensions=false"]
