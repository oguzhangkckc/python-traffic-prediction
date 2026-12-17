"""rclone komut tabanı ve küçük yardımcılar.

Arşiv yükleme (src/scripts/archive), içerik indirme (segment_forecast.ingest) ve B2 erişim
kontrolü aynı ağ bayraklarını buradan alır.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Any

# B2'nin native indirme host'ları (f00X.backblazeb2.com) Türkiye'de BTK tarafından engelli: TCP
# açılıyor, TLS kurulmuyor. rclone varsayılanları (60 sn contimeout, 10 low-level retry) tek bir
# çağrıyı dakikalarca asıyordu; bu bayraklar takılan bağlantıyı hızlıca düşürür.
NETWORK_FLAGS: tuple[str, ...] = (
    "--contimeout", "15s",
    "--timeout", "120s",
    "--low-level-retries", "3",
    "--retries", "3",
    # Aynı içerikli nesnede mtime güncellemek için rclone indirme host'una HEAD atıp takılıyordu.
    "--no-update-modtime",
)
DOWNLOAD_TIMEOUT_PER_DAY_SECONDS = 120
EXIT_DIR_NOT_FOUND = 3
EXIT_FILE_NOT_FOUND = 4


class RcloneError(RuntimeError):
    def __init__(self, message: str, returncode: int | None = None, output: str = "") -> None:
        super().__init__(message)
        self.returncode = returncode
        self.output = output


@dataclass(frozen=True)
class RemoteFile:
    path: str
    size: int
    sha1: str | None


def rclone_base(settings: Any, *flags: str) -> list[str]:
    """rclone + config + ağ bayrakları + flags + ARCHIVE_RCLONE_EXTRA_ARGS.

    Ek argümanlar en sonda: env'deki değer aynı bayrağın kod içi değerini ezebilsin.
    """
    cmd = [settings.rclone_bin]
    if settings.rclone_config:
        cmd += ["--config", settings.rclone_config]
    cmd += NETWORK_FLAGS
    cmd += flags
    cmd += list(getattr(settings, "rclone_extra_argv", ()) or ())
    return cmd


def download_remote(settings: Any) -> str:
    """İçerik indiren yolların remote'u: ARCHIVE_DOWNLOAD_REMOTE, boşsa ARCHIVE_B2_REMOTE."""
    return getattr(settings, "download_remote", "") or settings.b2_remote


def _tail(text: str, limit: int = 300) -> str:
    lines = [ln for ln in (text or "").strip().splitlines() if ln.strip()]
    return (lines[-1] if lines else "")[-limit:]


def _normalize_hashes(hashes: dict[str, str] | None) -> dict[str, str]:
    return {k.lower().replace("-", ""): v for k, v in (hashes or {}).items() if v}


def list_files(settings: Any, remote_dir: str, *, timeout: float = 120) -> dict[str, RemoteFile]:
    """remote_dir altındaki tüm dosyalar (göreli yol → RemoteFile), hash'ler listeleme API'sinden.

    Dizin yoksa boş sözlük; başka her hata RcloneError (yokluk ile hata ayrımı 'lost' kararı için şart).
    """
    cmd = rclone_base(settings) + ["lsjson", "-R", "--files-only", "--hash", "--no-mimetype", remote_dir]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"rclone lsjson zaman aşımı ({timeout:.0f} sn): {remote_dir}") from exc
    if proc.returncode == EXIT_DIR_NOT_FOUND:
        return {}
    if proc.returncode != 0:
        raise RcloneError(
            f"rclone lsjson başarısız (exit {proc.returncode}): {_tail(proc.stderr)}",
            proc.returncode, proc.stderr,
        )
    out: dict[str, RemoteFile] = {}
    for item in json.loads(proc.stdout or "[]"):
        if item.get("IsDir"):
            continue
        hashes = _normalize_hashes(item.get("Hashes"))
        out[item["Path"]] = RemoteFile(item["Path"], int(item.get("Size", -1)), hashes.get("sha1"))
    return out


def cat_file(settings: Any, remote_path: str, *, timeout: float = 30) -> bytes:
    """Küçük bir dosyanın içeriğini indirir (B2 erişim kontrolü, sidecar okuma)."""
    cmd = rclone_base(settings) + ["cat", remote_path]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"rclone cat zaman aşımı ({timeout:.0f} sn): {remote_path}") from exc
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace")
        raise RcloneError(f"rclone cat başarısız (exit {proc.returncode}): {_tail(err)}", proc.returncode, err)
    return proc.stdout


def list_top_dirs(settings: Any, remote: str, *, timeout: float = 30) -> list[str]:
    """Remote kökündeki klasörler (hafif listeleme: tek API çağrısı)."""
    cmd = rclone_base(settings) + ["lsf", "--dirs-only", "--max-depth", "1", remote]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RcloneError(f"rclone lsf zaman aşımı ({timeout:.0f} sn): {remote}") from exc
    if proc.returncode != 0:
        raise RcloneError(
            f"rclone lsf başarısız (exit {proc.returncode}): {_tail(proc.stderr)}", proc.returncode, proc.stderr
        )
    return [ln.rstrip("/") for ln in proc.stdout.splitlines() if ln.strip()]
