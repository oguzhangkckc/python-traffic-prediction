"""SHA-256 checksum yardımcıları."""

from __future__ import annotations

import hashlib
from pathlib import Path

_CHUNK = 1024 * 1024  # 1 MB


def _digest(path: Path, algorithm: str) -> str:
    h = hashlib.new(algorithm)
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def sha256_file(path: Path) -> str:
    return _digest(path, "sha256")


def sha1_file(path: Path) -> str:
    """B2 nesnelerinin listelemede dönen hash'i SHA-1; indirmeden karşılaştırmak için."""
    return _digest(path, "sha1")


def read_checksum(text: str) -> str | None:
    """'<hex>  <dosya>' biçimindeki .sha256 içeriğinden hash'i döner."""
    parts = text.split()
    return parts[0].lower() if parts else None


def write_checksum_file(parquet_path: Path) -> Path:
    """<parquet_path>.sha256 dosyasını yazar ve yolunu döner."""
    digest = sha256_file(parquet_path)
    checksum_path = parquet_path.with_suffix(".parquet.sha256")
    checksum_path.write_text(f"{digest}  {parquet_path.name}\n", encoding="utf-8")
    return checksum_path


def write_sha256_sidecar(path: Path) -> Path:
    """<dosya adı>.sha256 (her uzantı için; parquet'te write_checksum_file ile aynı ad)."""
    sidecar = path.with_name(f"{path.name}.sha256")
    sidecar.write_text(f"{sha256_file(path)}  {path.name}\n", encoding="utf-8")
    return sidecar


def verify_checksum_file(parquet_path: Path) -> bool:
    """Eşlik eden .sha256 dosyasını kontrol eder."""
    checksum_path = parquet_path.with_suffix(".parquet.sha256")
    if not checksum_path.exists():
        return False
    stored = checksum_path.read_text(encoding="utf-8").split()[0]
    return sha256_file(parquet_path) == stored
