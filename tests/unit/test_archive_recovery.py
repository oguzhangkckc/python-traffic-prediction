"""Arşiv kurtarma: sınıflandırma, dry-run raporu, lost + tek mesaj, yüklemeden verified, tur sınırı.

B2 yerine yerel klasörler: yükleme remote'u (listeleme/doğrulama) ve ayrı indirme remote'u (.sha256 eşi).
"""

from __future__ import annotations

import hashlib
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from config.settings import ArchiveSettings
from src.infrastructure.rclone import RemoteFile
from src.scripts.archive import config as arc_cfg
from src.scripts.archive import recovery as rec
from src.scripts.archive.checksum import sha256_file

RCLONE = shutil.which("rclone")
pytestmark = pytest.mark.skipif(RCLONE is None, reason="rclone kurulu değil")

UTC = timezone.utc
TABLE = "segment_traffic"
NOW = datetime(2026, 12, 17, 10, 50, tzinfo=UTC)


def h(month: int, day: int, hour: int) -> datetime:
    return datetime(2026, month, day, hour, 0, tzinfo=UTC)


A, B, C = h(11, 12, 11), h(11, 12, 12), h(11, 12, 13)   # B2'de aynısı / yüklenecek / sha tutmuyor
D, E, F = h(11, 13, 11), h(11, 13, 12), h(11, 13, 13)   # yalnız B2'de / kayıp / kayıp
LIVE = h(12, 17, 8)                                     # DB'de verisi var → arşivleyicinin işi


def _settings(tmp_path: Path, **overrides) -> ArchiveSettings:
    config = tmp_path / "rclone.conf"
    config.touch()
    values = dict(
        local_dir=tmp_path / "exports", b2_remote=str(tmp_path / "up"), download_remote=str(tmp_path / "down"),
        rclone_bin=RCLONE or "rclone", rclone_config=str(config), rclone_timeout_seconds=30,
        recovery_hours_per_run=12, hour_lag=1,
    )
    values.update(overrides)
    return ArchiveSettings(_env_file=None, **values)


def _remote_path(root: str, hour: datetime) -> Path:
    return Path(arc_cfg.remote_dir_for(root, TABLE, hour)) / arc_cfg.parquet_name(TABLE, hour)


def _put(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _failed_row(store, hour, sha, size=None, **fields):
    defaults = dict(retry_count=30, last_attempt_at=NOW - timedelta(days=2), row_count=1000,
                    sha256=sha, file_size_bytes=size, error="rclone upload_dir başarısız")
    defaults.update(fields)
    return store.add_row(hour, "failed", **defaults)


@pytest.fixture
def world(tmp_path, fake_archive):
    settings = _settings(tmp_path)
    fake_archive.now = NOW
    for hour, content in ((A, b"aaaa"), (B, b"bbbb")):
        local = _put(arc_cfg.local_parquet_path(settings, TABLE, hour), content)
        _failed_row(fake_archive, hour, sha256_file(local), local.stat().st_size)
    _put(_remote_path(settings.b2_remote, A), b"aaaa")

    _put(arc_cfg.local_parquet_path(settings, TABLE, C), b"cccc")
    _failed_row(fake_archive, C, "0" * 64)

    d_sha = hashlib.sha256(b"dddd").hexdigest()
    _put(_remote_path(settings.b2_remote, D), b"dddd")
    sidecar = _remote_path(settings.download_remote, D).with_suffix(".parquet.sha256")
    _put(sidecar, f"{d_sha}  {arc_cfg.parquet_name(TABLE, D)}\n".encode())
    _failed_row(fake_archive, D, d_sha, 4)

    for hour in (E, F):
        _failed_row(fake_archive, hour, "e" * 64, 10)
    _failed_row(fake_archive, LIVE, None, retry_count=1, last_attempt_at=NOW - timedelta(hours=2))
    fake_archive.data_hours.add(LIVE)
    return SimpleNamespace(settings=settings, store=fake_archive)


class Events:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    async def __call__(self, level: str, title: str, detail: str) -> None:
        self.sent.append((level, title, detail))


def test_classify():
    remote = RemoteFile("x", 1, None)
    assert rec.classify(True, False, True, remote, False) == rec.LOCAL_MISMATCH
    assert rec.classify(True, True, True, remote, True) == rec.VERIFY_REMOTE
    assert rec.classify(True, True, False, None, False) == rec.UPLOAD
    assert rec.classify(False, False, True, remote, False) == rec.REMOTE_ONLY
    assert rec.classify(False, False, True, None, False) == rec.LOST
    assert rec.classify(False, False, False, None, False) == rec.UNKNOWN


def test_summarize_hours_ranges():
    hours = [h(8, 11, 11), h(8, 11, 12), h(8, 11, 13), h(8, 12, 11), h(11, 13, 13)]
    assert rec.summarize_hours(hours) == (
        "5 saat, 3 gün, 2026-08-11 11:00 → 2026-11-13 13:00 UTC, 3 aralık: "
        "2026-08-11 11:00–13:00, 2026-08-12 11:00, 2026-11-13 13:00"
    )
    assert rec.summarize_hours(hours, max_ranges=1).endswith("2026-08-11 11:00–13:00 … (+2)")
    assert rec.summarize_hours([]) == "0 saat"


async def test_dry_run_reports_counts_and_changes_nothing(world):
    before = {hour: (row.status, row.retry_count) for hour, row in world.store.rows.items()}
    report = await rec.run_recovery(world.store.session, world.settings, NOW, dry_run=True)

    assert report.candidates == [A, B, C, D, E, F]
    assert report.local_files == 3
    assert {k: len(v) for k, v in report.actions.items()} == {
        rec.VERIFY_REMOTE: 1, rec.UPLOAD: 1, rec.LOCAL_MISMATCH: 1, rec.REMOTE_ONLY: 1, rec.LOST: 2,
    }
    assert {hour: (row.status, row.retry_count) for hour, row in world.store.rows.items()} == before
    text = "\n".join(report.lines())
    assert "Kurtarma adayı (bitmemiş, DB'de verisi yok): 6 saat, 2 gün" in text
    assert "Yerel dosyası olan: 3 · sha256 tutan: 2 · tutmayan: 1" in text
    assert "B2'de aynısı zaten var (yüklemeden verified): 1" in text
    assert "Yerel kopyadan yüklenecek: 1 (tur başına 12)" in text
    assert "Kayıp (DB, yerel kopya ve B2'de yok → lost): 2 — 2 saat, 1 gün" in text
    assert "Bu tur:" not in text


async def test_run_recovers_marks_lost_once_and_leaves_mismatch(world):
    events = Events()
    report = await rec.run_recovery(world.store.session, world.settings, NOW, dry_run=False, notify_event=events)
    store, settings = world.store, world.settings

    assert report.recovered == [A, B, D]
    assert report.marked_lost == [E, F] and report.failed == []
    assert {hour: store.status(hour) for hour in (A, B, C, D, E, F, LIVE)} == {
        A: "cleaned", B: "cleaned", C: "failed", D: "cleaned", E: "lost", F: "lost", LIVE: "failed",
    }
    assert store.rows[C].error == rec.MISMATCH_NOTE
    assert not (Path(arc_cfg.b2_dir_for(settings, TABLE, A)) / "manifest.json").exists()  # yükleme yok
    assert _remote_path(settings.b2_remote, B).read_bytes() == b"bbbb"
    assert arc_cfg.local_parquet_path(settings, TABLE, B).exists()

    assert len(events.sent) == 1
    level, title, detail = events.sent[0]
    assert (level, title) == ("warning", "Arşivde kalıcı kayıp saatler")
    assert detail.startswith("2 saat, 1 gün, 2026-11-13 12:00 → 2026-11-13 13:00 UTC, 1 aralık: 2026-11-13 12:00–13:00")
    assert "~2,000 satır" in detail

    again = await rec.run_recovery(store.session, settings, NOW + timedelta(hours=1), dry_run=False,
                                   notify_event=events)
    assert again.candidates == [C] and len(events.sent) == 1


async def test_upload_batch_is_limited_and_backed_off_hours_wait(tmp_path, fake_archive):
    settings = _settings(tmp_path)
    fake_archive.now = NOW
    hours = [h(11, 1, i) for i in range(4)]
    for i, hour in enumerate(hours):
        local = _put(arc_cfg.local_parquet_path(settings, TABLE, hour), f"saat {i}".encode())
        _failed_row(fake_archive, hour, sha256_file(local), local.stat().st_size)
    fake_archive.rows[hours[0]].retry_count = 3
    fake_archive.rows[hours[0]].last_attempt_at = NOW - timedelta(hours=1)  # 4 sa bekleyecek

    report = await rec.run_recovery(fake_archive.session, settings, NOW, dry_run=False, limit=1)
    assert report.recovered == [hours[1]]
    assert report.deferred == 3
    assert [fake_archive.status(x) for x in hours] == ["failed", "cleaned", "failed", "failed"]
    assert fake_archive.rows[hours[0]].retry_count == 3


async def test_remote_only_with_wrong_sidecar_is_recorded_as_failure(tmp_path, fake_archive):
    settings = _settings(tmp_path)
    fake_archive.now = NOW
    _put(_remote_path(settings.b2_remote, D), b"dddd")
    _put(_remote_path(settings.download_remote, D).with_suffix(".parquet.sha256"), b"f" * 64)
    _failed_row(fake_archive, D, hashlib.sha256(b"dddd").hexdigest(), 4)

    report = await rec.run_recovery(fake_archive.session, settings, NOW, dry_run=False)
    assert report.recovered == [] and [x for x, _ in report.failed] == [D]
    assert fake_archive.status(D) == "failed" and fake_archive.rows[D].retry_count == 31
    assert fake_archive.rows[D].error.startswith("kurtarma: B2'deki nesnenin")


async def test_listing_error_never_marks_lost(tmp_path, fake_archive):
    settings = _settings(tmp_path, b2_remote="tanimsiz:traffic-archive")
    fake_archive.now = NOW
    for hour in (E, F):
        _failed_row(fake_archive, hour, "e" * 64, 10)
    events = Events()

    report = await rec.run_recovery(fake_archive.session, settings, NOW, dry_run=False, notify_event=events)
    assert report.count(rec.UNKNOWN) == 2 and report.marked_lost == []
    assert [fake_archive.status(x) for x in (E, F)] == ["failed", "failed"]
    assert events.sent == [] and report.listing_errors
    assert "B2 listelenemediği için karar verilemeyen: 2" in report.lines()


async def test_recover_archive_job_first_run_is_dry_run_with_report(world, fake_redis, notifier, monkeypatch):
    from src.infrastructure.notify.alerts import AlertManager
    from src.services import archive_worker

    settings = SimpleNamespace(archive=world.settings)
    alerts = AlertManager(fake_redis, notifier, clock=lambda: NOW)

    async def fake_alerts(_settings):
        return fake_redis, alerts

    monkeypatch.setattr("config.settings.get_settings", lambda: settings)
    monkeypatch.setattr("src.infrastructure.database.connection.AsyncSessionLocal", world.store.session)
    monkeypatch.setattr(archive_worker, "_alerts", fake_alerts)
    monkeypatch.setattr(archive_worker, "_utcnow", lambda: NOW)

    first = await archive_worker.recover_archive({})
    assert first["dry_run"] is True and first["recovered"] == 0
    assert world.store.status(E) == "failed"
    assert len(notifier.sent) == 1
    assert "Arşiv kurtarma — ilk tur (dry-run)" in notifier.sent[0]
    assert "Yerel dosyası olan: 3 · sha256 tutan: 2 · tutmayan: 1" in notifier.sent[0]
    assert "ARCHIVE_RECOVERY_ENABLED=false" in notifier.sent[0]

    second = await archive_worker.recover_archive({})
    assert second["dry_run"] is False and second["recovered"] == 3 and second["marked_lost"] == 2
    assert world.store.status(E) == "lost"
    assert sum("Arşivde kalıcı kayıp saatler" in m for m in notifier.sent) == 1


async def test_recover_archive_job_respects_kill_switch(world, monkeypatch):
    from src.services import archive_worker

    settings = SimpleNamespace(archive=_settings(Path(world.settings.local_dir).parent, recovery_enabled=False))
    monkeypatch.setattr("config.settings.get_settings", lambda: settings)
    assert await archive_worker.recover_archive({}) is None
