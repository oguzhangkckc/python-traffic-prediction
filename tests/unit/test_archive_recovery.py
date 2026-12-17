"""Arşiv kurtarma: sınıflandırma, dry-run raporu, lost + tek mesaj, yüklemeden verified, tur sınırı,
sha256'sı tutmayan yerel kopyalar (yeniden hash'leme / karantina), job kapalıyken CLI dry-run.

B2 yerine yerel klasörler: yükleme remote'u (listeleme/doğrulama) ve ayrı indirme remote'u (.sha256 eşi).
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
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


A, B, C = h(11, 12, 11), h(11, 12, 12), h(11, 12, 13)   # B2'de aynısı / yüklenecek / bozuk yerel kopya
G = h(11, 12, 14)                                       # sha tutmuyor ama okunuyor, satır sayısı aynı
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


def _parquet(path: Path, rows: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"segment_id": list(range(rows))}), path)
    return path


def _quarantined(settings: ArchiveSettings, hour: datetime, suffix: str = "") -> Path:
    local = arc_cfg.local_parquet_path(settings, TABLE, hour)
    rel = local.relative_to(settings.local_dir)
    return Path(settings.local_dir) / rec.QUARANTINE_DIR / rel.parent.with_name(rel.parent.name + suffix) / local.name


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
    _parquet(arc_cfg.local_parquet_path(settings, TABLE, G), 3)
    _failed_row(fake_archive, G, "1" * 64, 999, row_count=3)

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
    assert rec.classify(True, True, remote, True) == rec.VERIFY_REMOTE
    assert rec.classify(True, False, None, False) == rec.UPLOAD
    assert rec.classify(False, True, remote, False) == rec.REMOTE_ONLY
    assert rec.classify(False, True, None, False) == rec.LOST
    assert rec.classify(False, False, None, False) == rec.UNKNOWN


def test_inspect_mismatched(tmp_path):
    good = _parquet(tmp_path / "good.parquet", 3)
    assert rec.inspect_mismatched(good, 3) == (rec.RESHA, "okunabiliyor, 3 satır archive_state ile aynı")
    assert rec.inspect_mismatched(good, 4) == (
        rec.QUARANTINE, "satır sayısı tutmuyor (dosyada 3, archive_state'te 4)"
    )
    assert rec.inspect_mismatched(good, None)[0] == rec.QUARANTINE

    data = good.read_bytes()
    truncated = _put(tmp_path / "truncated.parquet", data[: len(data) // 2] + data[-64:])
    not_parquet = _put(tmp_path / "text.parquet", b"cccc")
    for bad in (truncated, not_parquet):
        action, note = rec.inspect_mismatched(bad, 3)
        assert action == rec.QUARANTINE and note.startswith("okunamıyor (")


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

    assert report.candidates == [A, B, C, G, D, E, F]
    assert report.local_files == 4
    assert {k: len(v) for k, v in report.actions.items()} == {
        rec.VERIFY_REMOTE: 1, rec.UPLOAD: 2, rec.REMOTE_ONLY: 1, rec.LOST: 3,
    }
    assert dict(report.local_fixes) == {rec.QUARANTINE: [C], rec.RESHA: [G]}
    assert {hour: (row.status, row.retry_count) for hour, row in world.store.rows.items()} == before
    assert world.store.rows[G].sha256 == "1" * 64
    assert arc_cfg.local_parquet_path(world.settings, TABLE, C).read_bytes() == b"cccc"
    assert not (Path(world.settings.local_dir) / rec.QUARANTINE_DIR).exists()

    lines = report.lines()
    assert "Kurtarma adayı (bitmemiş, DB'de verisi yok): 7 saat, 2 gün" in lines[0]
    assert lines[1:4] == [
        "Yerel dosyası olan: 4 · sha256 tutan: 2 · tutmayan: 2",
        "sha256 tutmayan, okunabilen ve satır sayısı tutan (sha256 yenilenip yüklenecek): 1 — "
        "1 saat, 1 gün, 2026-11-12 14:00 → 2026-11-12 14:00 UTC, 1 aralık: 2026-11-12 14:00",
        "sha256 tutmayan, okunamayan ya da satır sayısı tutmayan (_quarantine/ altına taşınacak, "
        "B2'de de yoksa lost): 1 — 1 saat, 1 gün, 2026-11-12 13:00 → 2026-11-12 13:00 UTC, 1 aralık: "
        "2026-11-12 13:00",
    ]
    text = "\n".join(lines)
    assert "B2'de aynısı zaten var (yüklemeden verified): 1" in text
    assert "Yerel kopyadan yüklenecek: 2 (tur başına 12)" in text
    assert "Kayıp (DB'de ve B2'de yok, geçerli yerel kopya yok → lost): 3 — 3 saat, 2 gün" in text
    assert "Bu tur:" not in text


async def test_run_recovers_reshas_quarantines_and_marks_lost_once(world):
    events = Events()
    report = await rec.run_recovery(world.store.session, world.settings, NOW, dry_run=False, notify_event=events)
    store, settings = world.store, world.settings

    assert report.recovered == [A, B, G, D]
    assert report.marked_lost == [C, E, F] and report.failed == []
    assert report.reshaed == [G] and report.quarantined == [C]
    assert {hour: store.status(hour) for hour in (A, B, C, G, D, E, F, LIVE)} == {
        A: "cleaned", B: "cleaned", C: "lost", G: "cleaned", D: "cleaned", E: "lost", F: "lost", LIVE: "failed",
    }
    assert not (Path(arc_cfg.b2_dir_for(settings, TABLE, A)) / "manifest.json").exists()  # yükleme yok
    assert _remote_path(settings.b2_remote, B).read_bytes() == b"bbbb"
    assert arc_cfg.local_parquet_path(settings, TABLE, B).exists()

    local_g = arc_cfg.local_parquet_path(settings, TABLE, G)
    assert store.rows[G].sha256 == sha256_file(local_g)
    assert store.rows[G].file_size_bytes == local_g.stat().st_size
    assert f"sha256 güncellendi (eski: {'1' * 64})" in store.rows[G].error
    assert _remote_path(settings.b2_remote, G).read_bytes() == local_g.read_bytes()
    remote_sidecar = _remote_path(settings.b2_remote, G).with_suffix(".parquet.sha256").read_text()
    assert remote_sidecar.split()[0] == sha256_file(local_g)

    assert not arc_cfg.local_dir_for(settings, TABLE, C).exists()
    assert _quarantined(settings, C).read_bytes() == b"cccc"
    assert "okunamıyor" in store.rows[C].error and rec.QUARANTINE_DIR in store.rows[C].error

    assert len(events.sent) == 1
    level, title, detail = events.sent[0]
    assert (level, title) == ("warning", "Arşivde kalıcı kayıp saatler")
    assert detail.startswith(
        "3 saat, 2 gün, 2026-11-12 13:00 → 2026-11-13 13:00 UTC, 2 aralık: 2026-11-12 13:00, 2026-11-13 12:00–13:00"
    )
    assert "~3,000 satır" in detail
    assert "1 saatin yerel kopyası okunamadı ya da satır sayısı tutmadı" in detail
    assert "Bu tur: kurtarılan 4, sha256 yenilenen 1, karantinaya taşınan 1, lost işaretlenen 3" in report.lines()[-1]

    again = await rec.run_recovery(store.session, settings, NOW + timedelta(hours=1), dry_run=False,
                                   notify_event=events)
    assert again.candidates == [] and len(events.sent) == 1


async def test_row_count_mismatch_is_quarantined_next_to_earlier_copy(tmp_path, fake_archive):
    settings = _settings(tmp_path)
    fake_archive.now = NOW
    local = _parquet(arc_cfg.local_parquet_path(settings, TABLE, E), 3)
    _failed_row(fake_archive, E, "2" * 64, local.stat().st_size, row_count=5)
    _put(_quarantined(settings, E), b"earlier")

    report = await rec.run_recovery(fake_archive.session, settings, NOW, dry_run=False)
    assert report.marked_lost == [E] and report.quarantined == [E]
    assert fake_archive.status(E) == "lost"
    assert "satır sayısı tutmuyor (dosyada 3, archive_state'te 5)" in fake_archive.rows[E].error
    assert _quarantined(settings, E).read_bytes() == b"earlier"
    assert pq.read_table(_quarantined(settings, E, ".1")).num_rows == 3
    assert not local.exists()


async def test_quarantined_hour_with_b2_object_is_verified_not_lost(tmp_path, fake_archive):
    settings = _settings(tmp_path)
    fake_archive.now = NOW
    d_sha = hashlib.sha256(b"dddd").hexdigest()
    _put(arc_cfg.local_parquet_path(settings, TABLE, D), b"bozuk")
    _put(_remote_path(settings.b2_remote, D), b"dddd")
    _put(_remote_path(settings.download_remote, D).with_suffix(".parquet.sha256"), d_sha.encode())
    _failed_row(fake_archive, D, d_sha, 4)

    report = await rec.run_recovery(fake_archive.session, settings, NOW, dry_run=False)
    assert report.local_fixes[rec.QUARANTINE] == [D] and report.count(rec.REMOTE_ONLY) == 1
    assert report.recovered == [D] and report.marked_lost == []
    assert fake_archive.status(D) == "cleaned"
    assert _quarantined(settings, D).read_bytes() == b"bozuk"


async def test_resha_with_identical_b2_object_skips_upload(tmp_path, fake_archive):
    settings = _settings(tmp_path)
    fake_archive.now = NOW
    local = _parquet(arc_cfg.local_parquet_path(settings, TABLE, B), 4)
    _put(_remote_path(settings.b2_remote, B), local.read_bytes())
    _failed_row(fake_archive, B, "3" * 64, 1, row_count=4)

    report = await rec.run_recovery(fake_archive.session, settings, NOW, dry_run=False)
    assert report.reshaed == [B] and report.count(rec.VERIFY_REMOTE) == 1
    assert report.recovered == [B] and fake_archive.status(B) == "cleaned"
    assert fake_archive.rows[B].sha256 == sha256_file(local)
    assert not (Path(arc_cfg.b2_dir_for(settings, TABLE, B)) / "manifest.json").exists()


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
    assert "Yerel dosyası olan: 4 · sha256 tutan: 2 · tutmayan: 2" in notifier.sent[0]
    assert "_quarantine/ altına taşınacak" in notifier.sent[0]
    assert "ARCHIVE_RECOVERY_ENABLED=false" in notifier.sent[0]

    second = await archive_worker.recover_archive({})
    assert second["dry_run"] is False and second["recovered"] == 4 and second["marked_lost"] == 3
    assert world.store.status(E) == "lost"
    assert sum("Arşivde kalıcı kayıp saatler" in m for m in notifier.sent) == 1


async def test_recover_archive_job_respects_kill_switch(world, monkeypatch):
    from src.services import archive_worker

    settings = SimpleNamespace(archive=_settings(Path(world.settings.local_dir).parent, recovery_enabled=False))
    monkeypatch.setattr("config.settings.get_settings", lambda: settings)
    assert await archive_worker.recover_archive({}) is None


class _Engine:
    disposed = False

    async def dispose(self) -> None:
        self.disposed = True


def test_cli_dry_run_works_while_job_is_disabled(world, monkeypatch, capsys):
    from src.scripts.archive import recover
    from src.services import archive_worker

    archive = _settings(Path(world.settings.local_dir).parent, recovery_enabled=False)
    engine = _Engine()
    before = {hour: (row.status, row.sha256, row.error) for hour, row in world.store.rows.items()}
    monkeypatch.setattr("config.settings.get_settings", lambda: SimpleNamespace(archive=archive))
    monkeypatch.setattr("src.infrastructure.database.connection.AsyncSessionLocal", world.store.session)
    monkeypatch.setattr("src.infrastructure.database.connection.engine", engine)
    monkeypatch.setattr(sys, "argv", ["recover", "--dry-run"])

    with pytest.raises(SystemExit) as exit_info:
        recover.main()

    out = capsys.readouterr().out
    assert exit_info.value.code == 0 and engine.disposed
    assert "Kurtarma adayı (bitmemiş, DB'de verisi yok): 7 saat, 2 gün" in out
    assert "Yerel dosyası olan: 4 · sha256 tutan: 2 · tutmayan: 2" in out
    assert out.rstrip().endswith("--dry-run: işlem yapılmadı.")
    assert {hour: (row.status, row.sha256, row.error) for hour, row in world.store.rows.items()} == before
    assert arc_cfg.local_parquet_path(archive, TABLE, C).exists()
    assert asyncio.run(archive_worker.recover_archive({})) is None
