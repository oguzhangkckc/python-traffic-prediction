"""rclone tabanlı B2 upload ve doğrulama.

Upload: rclone copy (3x exponential backoff)
Verify: rclone lsjson ile boyut ve varlık kontrolü
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
from pathlib import Path

from config.settings import ArchiveSettings

logger = logging.getLogger(__name__)

_UPLOAD_TIMEOUT = 300   # saniye — tek dosya için max bekleme
_VERIFY_TIMEOUT = 120


def _rclone_base(settings: ArchiveSettings) -> list[str]:
    return [
        settings.rclone_bin,
        "--config", settings.rclone_config,
        "--no-check-certificate",
    ]


def _run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )


async def upload_file(
    local_path: Path,
    b2_dir: str,
    settings: ArchiveSettings,
) -> None:
    """Tek dosyayı B2 klasörüne yükler. 3 denemede başarısız olursa exception fırlatır."""
    cmd = _rclone_base(settings) + [
        "copy",
        str(local_path),
        b2_dir,
        "--progress",
    ]

    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            await asyncio.get_event_loop().run_in_executor(
                None, lambda c=cmd: _run(c, _UPLOAD_TIMEOUT)
            )
            logger.info("upload_file: %s → %s (deneme %d)", local_path.name, b2_dir, attempt)
            return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            last_error = e
            wait = 2 ** attempt
            stderr = getattr(e, "stderr", "")
            logger.warning(
                "upload_file: deneme %d başarısız — %s — %ds bekleniyor",
                attempt, stderr[:200], wait,
            )
            await asyncio.sleep(wait)

    raise RuntimeError(f"rclone upload başarısız (3 deneme): {local_path}") from last_error


async def upload_dir(
    local_dir: Path,
    b2_dir: str,
    settings: ArchiveSettings,
) -> None:
    """Bir saatlik export klasörünün tamamını (parquet + sha256 + manifest) B2'ye yükler."""
    cmd = _rclone_base(settings) + [
        "copy",
        str(local_dir),
        b2_dir,
        "--progress",
    ]

    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            await asyncio.get_event_loop().run_in_executor(
                None, lambda c=cmd: _run(c, _UPLOAD_TIMEOUT)
            )
            logger.info("upload_dir: %s → %s (deneme %d)", local_dir, b2_dir, attempt)
            return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            last_error = e
            wait = 2 ** attempt
            logger.warning("upload_dir: deneme %d başarısız — %ds bekleniyor", attempt, wait)
            await asyncio.sleep(wait)

    raise RuntimeError(f"rclone upload_dir başarısız (3 deneme): {local_dir}") from last_error


async def verify_remote_file(
    b2_path: str,
    expected_size: int,
    settings: ArchiveSettings,
) -> bool:
    """B2'de dosyanın var olup olmadığını ve boyutunun eşleşip eşleşmediğini kontrol eder."""
    # b2_path → klasör + dosya adı ayrıştır
    parts = b2_path.rsplit("/", 1)
    if len(parts) != 2:
        logger.error("verify_remote_file: geçersiz b2_path: %s", b2_path)
        return False

    b2_dir, filename = parts

    cmd = _rclone_base(settings) + [
        "lsjson",
        b2_dir,
    ]

    try:
        proc = await asyncio.get_event_loop().run_in_executor(
            None, lambda c=cmd: _run(c, _VERIFY_TIMEOUT)
        )
        entries = json.loads(proc.stdout)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, json.JSONDecodeError) as e:
        logger.error("verify_remote_file: lsjson hatası: %s", e)
        return False

    for entry in entries:
        if entry.get("Name") == filename:
            remote_size = entry.get("Size", -1)
            if remote_size == expected_size:
                return True
            logger.error(
                "verify_remote_file: boyut uyuşmazlığı — beklenen %d, uzakta %d",
                expected_size, remote_size,
            )
            return False

    logger.error("verify_remote_file: dosya B2'de bulunamadı: %s", b2_path)
    return False


def delete_local(*paths: Path) -> None:
    """Lokal geçici dosyaları sil. Yalnızca verify sonrası çağrılır."""
    for p in paths:
        try:
            if p.exists():
                p.unlink()
        except OSError as e:
            logger.warning("delete_local: %s silinemedi: %s", p, e)
