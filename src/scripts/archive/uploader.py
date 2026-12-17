"""rclone tabanlı B2 upload ve doğrulama.

Upload: rclone copy (3x exponential backoff)
Verify: yükleme remote'unun listelemesinden (rclone lsjson) boyut + SHA-1; indirme yok
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from pathlib import Path

from config.settings import ArchiveSettings
from src.infrastructure.rclone import RemoteFile, list_files, rclone_base
from src.scripts.archive.checksum import sha1_file

logger = logging.getLogger(__name__)


def _rclone_base(settings: ArchiveSettings) -> list[str]:
    return rclone_base(
        settings,
        "--no-check-certificate",
        # Pi + küçük dosyalar: paralel handshake açma, tek akışta yükle.
        "--transfers", "1",
        "--checkers", "1",
        # Non-TTY log: --progress binlerce satır basıyordu; tek-satır stats yeter.
        "--stats-one-line",
        "--stats", "30s",
    )


async def _run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    output_lines: list[str] = []

    async def _drain_output() -> None:
        if proc.stdout is None:
            return

        while True:
            raw_line = await proc.stdout.readline()
            if not raw_line:
                break

            line = raw_line.decode("utf-8", "replace").rstrip()
            output_lines.append(line)
            logger.info("rclone: %s", line)

    drain_task = asyncio.create_task(_drain_output())

    try:
        return_code = await asyncio.wait_for(proc.wait(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        proc.kill()
        await proc.wait()
        await drain_task
        output = "\n".join(output_lines)
        raise subprocess.TimeoutExpired(
            cmd=cmd,
            timeout=timeout,
            output=output,
            stderr=output,
        ) from exc

    await drain_task

    output = "\n".join(output_lines)
    if return_code != 0:
        raise subprocess.CalledProcessError(
            returncode=return_code,
            cmd=cmd,
            output=output,
            stderr=output,
        )

    return subprocess.CompletedProcess(cmd, return_code, output, output)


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
    ]

    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            logger.info(
                "upload_file: başlatılıyor — %s → %s (deneme %d, timeout=%ds)",
                local_path.name,
                b2_dir,
                attempt,
                settings.rclone_timeout_seconds,
            )
            await _run(cmd, settings.rclone_timeout_seconds)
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
    ]

    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            logger.info(
                "upload_dir: başlatılıyor — %s → %s (deneme %d, timeout=%ds)",
                local_dir,
                b2_dir,
                attempt,
                settings.rclone_timeout_seconds,
            )
            await _run(cmd, settings.rclone_timeout_seconds)
            logger.info("upload_dir: %s → %s (deneme %d)", local_dir, b2_dir, attempt)
            return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            last_error = e
            wait = 2 ** attempt
            # TimeoutExpired'da stderr bytes olabilir; CalledProcessError'da str.
            stderr = getattr(e, "stderr", "") or ""
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", "replace")
            kind = "timeout" if isinstance(e, subprocess.TimeoutExpired) else "hata"
            logger.warning(
                "upload_dir: deneme %d başarısız (%s) — %s — %ds bekleniyor",
                attempt, kind, stderr[:300], wait,
            )
            await asyncio.sleep(wait)

    raise RuntimeError(f"rclone upload_dir başarısız (3 deneme): {local_dir}") from last_error


def remote_matches_local(remote: RemoteFile | None, local_path: Path) -> bool:
    """B2 nesnesi yerel dosyayla aynı mı: boyut + listelemedeki SHA-1.

    B2 API sha256 vermez; SHA-1'i B2 yüklemede kendisi hesaplar. Yerel dosyanın sha256'sı
    archive_state'tekiyle aynı olduğundan bu, uzak içeriğin kayıtlı sha256'yla aynı olduğunu indirmeden
    kanıtlar. Hash dönmeyen remote'ta (ör. S3 ETag) eşleşme sayılmaz.
    """
    if remote is None or remote.sha1 is None or remote.size != local_path.stat().st_size:
        return False
    return remote.sha1.lower() == sha1_file(local_path)


async def verify_remote_file(b2_dir: str, local_path: Path, settings: ArchiveSettings) -> None:
    """Yükleme sonrası doğrulama: yükleme remote'unun listelemesinden boyut + SHA-1 (indirme yok)."""
    files = await asyncio.to_thread(list_files, settings, b2_dir)
    if not remote_matches_local(files.get(local_path.name), local_path):
        raise RuntimeError(f"B2 doğrulama başarısız (boyut/SHA-1 uyuşmuyor ya da nesne yok): {b2_dir}/{local_path.name}")
    logger.info("verify_remote_file: %s/%s doğrulandı", b2_dir, local_path.name)


def delete_local(*paths: Path) -> None:
    """Lokal geçici dosyaları sil. Yalnızca verify sonrası çağrılır."""
    for p in paths:
        try:
            if p.exists():
                p.unlink()
        except OSError as e:
            logger.warning("delete_local: %s silinemedi: %s", p, e)
