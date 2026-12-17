"""Archive path resolver — local dosya yolları ve B2 uzak yolları."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from config.settings import ArchiveSettings


def local_dir_for(settings: ArchiveSettings, table: str, hour_bucket: datetime) -> Path:
    """Bir saatlik export için lokal klasör yolu."""
    return (
        settings.local_dir
        / table
        / f"year={hour_bucket.year}"
        / f"month={hour_bucket.month:02d}"
        / f"day={hour_bucket.day:02d}"
        / f"hour={hour_bucket.hour:02d}"
    )


def local_parquet_path(settings: ArchiveSettings, table: str, hour_bucket: datetime) -> Path:
    stem = f"{table}_{hour_bucket.strftime('%Y-%m-%d_%H')}"
    return local_dir_for(settings, table, hour_bucket) / f"{stem}.parquet"


def local_checksum_path(settings: ArchiveSettings, table: str, hour_bucket: datetime) -> Path:
    return local_parquet_path(settings, table, hour_bucket).with_suffix(".parquet.sha256")


def local_manifest_path(settings: ArchiveSettings, table: str, hour_bucket: datetime) -> Path:
    return local_dir_for(settings, table, hour_bucket) / "manifest.json"


def remote_dir_for(remote: str, table: str, hour_bucket: datetime) -> str:
    """Verilen remote altında bir saatin klasörü (yükleme ve indirme remote'ları aynı düzeni paylaşır)."""
    return (
        f"{remote}/{table}"
        f"/year={hour_bucket.year}"
        f"/month={hour_bucket.month:02d}"
        f"/day={hour_bucket.day:02d}"
        f"/hour={hour_bucket.hour:02d}"
    )


def parquet_name(table: str, hour_bucket: datetime) -> str:
    return f"{table}_{hour_bucket.strftime('%Y-%m-%d_%H')}.parquet"


def b2_dir_for(settings: ArchiveSettings, table: str, hour_bucket: datetime) -> str:
    """B2 remote klasör yolu (rclone formatı)."""
    return remote_dir_for(settings.b2_remote, table, hour_bucket)


def b2_parquet_path(settings: ArchiveSettings, table: str, hour_bucket: datetime) -> str:
    stem = f"{table}_{hour_bucket.strftime('%Y-%m-%d_%H')}"
    return f"{b2_dir_for(settings, table, hour_bucket)}/{stem}.parquet"


def b2_checksum_path(settings: ArchiveSettings, table: str, hour_bucket: datetime) -> str:
    stem = f"{table}_{hour_bucket.strftime('%Y-%m-%d_%H')}"
    return f"{b2_dir_for(settings, table, hour_bucket)}/{stem}.parquet.sha256"


def b2_manifest_path(settings: ArchiveSettings, table: str, hour_bucket: datetime) -> str:
    return f"{b2_dir_for(settings, table, hour_bucket)}/manifest.json"


def b2_daily_manifest_path(settings: ArchiveSettings, date_str: str) -> str:
    """Örnek: b2:traffic-archive/daily_manifests/2026-05-02.json"""
    return f"{settings.b2_remote}/daily_manifests/{date_str}.json"
