"""SHA-256 checksum yardımcıları."""

from __future__ import annotations

import hashlib
from pathlib import Path

_CHUNK = 1024 * 1024  # 1 MB


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def write_checksum_file(parquet_path: Path) -> Path:
    """<parquet_path>.sha256 dosyasını yazar ve yolunu döner."""
    digest = sha256_file(parquet_path)
    checksum_path = parquet_path.with_suffix(".parquet.sha256")
    checksum_path.write_text(f"{digest}  {parquet_path.name}\n", encoding="utf-8")
    return checksum_path


def verify_checksum_file(parquet_path: Path) -> bool:
    """Eşlik eden .sha256 dosyasını kontrol eder."""
    checksum_path = parquet_path.with_suffix(".parquet.sha256")
    if not checksum_path.exists():
        return False
    stored = checksum_path.read_text(encoding="utf-8").split()[0]
    return sha256_file(parquet_path) == stored
