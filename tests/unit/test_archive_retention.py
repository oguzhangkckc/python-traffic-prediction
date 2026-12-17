"""Koşullu silme (backstop) ve yerel arşiv kopyalarının tutulma süresi."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from config.settings import ArchiveSettings
from src.scripts.archive import backstop
from src.scripts.archive import config as arc_cfg
from src.scripts.archive.checksum import sha256_file
from src.scripts.archive.local_copies import prune_local_copies, scan_local_hours

UTC = timezone.utc
TABLE = "segment_traffic"
NOW = datetime(2026, 12, 17, 10, 40, tzinfo=UTC)


def h(month: int, day: int, hour: int) -> datetime:
    return datetime(2026, month, day, hour, 0, tzinfo=UTC)


def _put_local(settings, hour: datetime, content: bytes = b"parquet") -> Path:
    path = arc_cfg.local_parquet_path(settings, TABLE, hour)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    (path.parent / "manifest.json").write_text("{}")
    return path


def _disk(*values):
    seq = list(values)

    def pct():
        return seq.pop(0) if len(seq) > 1 else seq[0]

    return pct


# ── yerel kopyalar ────────────────────────────────────────────────────────────

async def test_prune_expired_and_early_only_for_archived_hours(tmp_path, fake_archive):
    settings = SimpleNamespace(local_dir=tmp_path / "exports", local_keep_days=35)
    old_verified, old_failed, no_state = h(11, 1, 5), h(11, 1, 6), h(10, 20, 0)
    recent = [h(12, 5, 0), h(12, 10, 0), h(12, 15, 0)]
    for hour in (old_verified, old_failed, no_state, *recent):
        _put_local(settings, hour)
    fake_archive.add_row(old_verified, "cleaned")
    fake_archive.add_row(old_failed, "failed")
    fake_archive.add_row(recent[0], "verified")
    fake_archive.add_row(recent[1], "cleaned")
    fake_archive.add_row(recent[2], "verified")

    report = await prune_local_copies(fake_archive.session, settings, NOW, _disk(85.0, 81.0, 79.0))
    assert (report.expired, report.early, report.kept_unfinished) == (1, 2, 2)
    assert report.freed_bytes > 0
    assert sorted(scan_local_hours(settings.local_dir)) == [no_state, old_failed, recent[2]]
    assert (settings.local_dir / TABLE).is_dir()


async def test_prune_removes_empty_parent_dirs(tmp_path, fake_archive):
    settings = SimpleNamespace(local_dir=tmp_path / "exports", local_keep_days=35)
    _put_local(settings, h(10, 1, 0))
    fake_archive.add_row(h(10, 1, 0), "verified")
    await prune_local_copies(fake_archive.session, settings, NOW, lambda: 40.0)
    assert list((settings.local_dir / TABLE).iterdir()) == []


async def test_prune_without_disk_info_only_expires(tmp_path, fake_archive):
    settings = SimpleNamespace(local_dir=tmp_path / "exports", local_keep_days=35)
    _put_local(settings, h(12, 15, 0))
    fake_archive.add_row(h(12, 15, 0), "verified")
    report = await prune_local_copies(fake_archive.session, settings, NOW, lambda: None)
    assert (report.expired, report.early) == (0, 0)


# ── backstop ──────────────────────────────────────────────────────────────────

def test_can_delete():
    assert backstop.can_delete("verified", False) and backstop.can_delete("cleaned", False)
    assert backstop.can_delete("failed", True) and backstop.can_delete(None, True)
    assert not backstop.can_delete("failed", False) and not backstop.can_delete(None, False)
    assert not backstop.can_delete("lost", False)


@pytest.fixture
def retention(tmp_path, fake_archive, monkeypatch):
    settings = ArchiveSettings(_env_file=None, local_dir=tmp_path / "exports", backstop_days=10,
                               emergency_disk_pct=90.0)
    dropped: list[datetime] = []
    exports: list[datetime] = []
    failing_exports: set[datetime] = set()

    async def fake_drop(session, table, older_than):
        dropped.append(older_than)
        return 1

    async def fake_export(session, hour_bucket, dest_path, row_group_size, compression):
        if hour_bucket in failing_exports:
            raise OSError("disk dolu")
        exports.append(hour_bucket)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(b"acil export")
        return SimpleNamespace(row_count=900, file_size_bytes=dest_path.stat().st_size)

    monkeypatch.setattr(backstop, "drop_chunks_before", fake_drop)
    monkeypatch.setattr(backstop, "export_segment_traffic", fake_export)
    fake_archive.now = NOW
    return SimpleNamespace(settings=settings, store=fake_archive, dropped=dropped, exports=exports,
                           failing_exports=failing_exports)


V, L, X, N = h(12, 6, 0), h(12, 6, 1), h(12, 6, 2), h(12, 6, 3)   # sınır 2026-12-07 10:00
RECENT = h(12, 8, 0)


def _seed(r):
    r.store.data_hours.update({V, L, X, N, RECENT})
    r.store.add_row(V, "verified")
    local = _put_local(r.settings, L)
    r.store.add_row(L, "failed", sha256=sha256_file(local), retry_count=40)
    r.store.add_row(X, "failed", sha256="0" * 64, retry_count=40)


async def test_backstop_deletes_only_archived_or_locally_copied_hours(retention):
    _seed(retention)
    report = await backstop.run_backstop(retention.store.session, retention.settings, NOW, lambda: 50.0)

    assert report.deleted == [V, L] and report.blocked == [X, N] and not report.emergency
    assert retention.store.data_hours == {X, N, RECENT}
    assert retention.store.status(V) == "cleaned"
    assert retention.store.status(L) == "failed"  # B2'ye kurtarma yükleyecek
    assert retention.dropped == [] and retention.exports == []


async def test_emergency_exports_then_deletes_oldest_until_disk_recovers(retention):
    _seed(retention)
    retention.failing_exports.add(N)
    report = await backstop.run_backstop(
        retention.store.session, retention.settings, NOW, _disk(95.0, 93.0, 85.0)
    )
    store = retention.store

    assert report.emergency
    assert report.deleted == [V, L, X, N]
    assert report.emergency_exported == [X] and report.emergency_lost == [N]
    assert report.blocked == []
    assert store.data_hours == {RECENT}
    assert store.status(X) == "exported"
    assert store.rows[X].sha256 == sha256_file(arc_cfg.local_parquet_path(retention.settings, TABLE, X))
    assert store.status(N) == "lost" and "disk acil durumu" in store.rows[N].error
    assert retention.dropped == [X + timedelta(hours=1), N + timedelta(hours=1)]


async def test_emergency_stops_when_disk_is_below_threshold(retention):
    retention.store.data_hours.update({RECENT, RECENT + timedelta(hours=1)})
    report = await backstop.run_backstop(retention.store.session, retention.settings, NOW, _disk(91.0, 89.0))
    assert report.deleted == [RECENT]
    assert retention.store.data_hours == {RECENT + timedelta(hours=1)}


# ── job: alarm akışı ──────────────────────────────────────────────────────────

async def test_backstop_job_fires_and_resolves_blocked_alarm(fake_redis, notifier, monkeypatch, tmp_path):
    from src.infrastructure.notify.alerts import AlertManager
    from src.services import archive_worker

    settings = SimpleNamespace(
        archive=ArchiveSettings(_env_file=None, local_dir=tmp_path, backstop_days=10, emergency_disk_pct=90.0),
        monitor=SimpleNamespace(disk_path=str(tmp_path)),
    )
    alerts = AlertManager(fake_redis, notifier, clock=lambda: NOW)
    reports = [
        backstop.BackstopReport(blocked=[X, N], disk_pct=70.0),
        backstop.BackstopReport(deleted=[X], emergency=True, emergency_lost=[N], disk_pct=95.0),
    ]

    async def fake_alerts(_settings):
        return fake_redis, alerts

    async def fake_run(*args):
        return reports.pop(0)

    monkeypatch.setattr("config.settings.get_settings", lambda: settings)
    monkeypatch.setattr("src.scripts.archive.backstop.run_backstop", fake_run)
    monkeypatch.setattr(archive_worker, "_alerts", fake_alerts)

    first = await archive_worker.enforce_retention_backstop({})
    assert first["blocked"] == 2
    assert notifier.sent[0].startswith("🚨 CRITICAL: Arşivlenmemiş eski veri silinemiyor")
    assert "2 saat" in notifier.sent[0]

    await archive_worker.enforce_retention_backstop({})
    assert notifier.sent[1].startswith("✅ Düzeldi: Arşivlenmemiş eski veri silinemiyor")
    assert notifier.sent[2].startswith("🚨 CRITICAL: Disk acil durumu: arşivlenmemiş veri silindi")
    assert "2026-12-06 03:00" in notifier.sent[2]
