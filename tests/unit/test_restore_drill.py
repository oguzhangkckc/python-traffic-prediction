"""Geri yükleme tatbikatı (plan 4.4): aday seçimi, dosya kontrolü, akış, atlama/uyuşmazlık alarmları."""

from __future__ import annotations

import random
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from config.settings import ArchiveSettings
from src.infrastructure.notify.alerts import AlertManager
from src.infrastructure.rclone import QUOTA, RcloneError
from src.scripts.archive import config as arc_cfg
from src.scripts.archive import restore_drill as drill
from src.scripts.archive.checksum import sha256_file
from src.scripts.archive.exporter import _get_schema
from src.services.b2_download_breaker import FAILURES_KEY, DownloadBreaker

UTC = timezone.utc
NOW = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)  # Pazar
HOUR = datetime(2026, 12, 1, 11, 0, tzinfo=UTC)
RCLONE = shutil.which("rclone")
needs_rclone = pytest.mark.skipif(RCLONE is None, reason="rclone kurulu değil")


def _write_hour(path: Path, rows: int = 50, schema: pa.Schema | None = None) -> Path:
    schema = schema or _get_schema()
    ts = [HOUR + timedelta(seconds=i) for i in range(rows)]
    data = {
        "collected_at": ts, "segment_id": list(range(rows)), "data_date": ts,
        "speed_kmh": [50.0] * rows, "congestion_class": [1] * rows,
        "data_type": ["x"] * rows, "data_time": ["11:00"] * rows,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({f.name: data[f.name] for f in schema}, schema=schema), path)
    return path


def test_is_due_on_sunday_or_after_a_skip():
    assert drill.is_due(NOW, 0)
    monday = NOW + timedelta(days=1)
    assert not drill.is_due(monday, 0)
    assert drill.is_due(monday, 1)


def test_pick_candidate_weights_old_cleaned_hours():
    old = drill.Candidate(NOW - timedelta(days=20), "cleaned", "a", 1)
    new_cleaned = drill.Candidate(NOW - timedelta(days=2), "cleaned", "b", 1)
    verified = drill.Candidate(NOW - timedelta(hours=3), "verified", "c", 1)
    rng = random.Random(7)
    picks = [drill.pick_candidate([old, new_cleaned, verified], NOW, rng) for _ in range(3000)]
    share = picks.count(old) / len(picks)
    assert 0.6 < share < 0.73  # 4 / (4 + 1 + 1)
    assert picks.count(verified) > 0 and picks.count(new_cleaned) > 0
    assert drill.pick_candidate([], NOW, rng) is None


def test_inspect_file_ok_and_each_problem(tmp_path):
    columns = drill.expected_columns()
    good = _write_hour(tmp_path / "good.parquet")
    digest = sha256_file(good)
    assert drill.inspect_file(good, digest, 50, columns) == (50, [])

    rows, problems = drill.inspect_file(good, "0" * 64, 49, columns)
    assert rows == 50
    assert problems[0].startswith("sha256 tutmuyor") and problems[1] == "satır sayısı 50, beklenen 49"

    garbage = tmp_path / "garbage.parquet"
    garbage.write_bytes(b"PAR1 bozuk")
    rows, problems = drill.inspect_file(garbage, sha256_file(garbage), 50, columns)
    assert rows is None and problems[-1].startswith("pyarrow okuyamadı")

    narrow = _write_hour(tmp_path / "narrow.parquet", schema=pa.schema(list(_get_schema())[:5]))
    _, problems = drill.inspect_file(narrow, sha256_file(narrow), 50, columns)
    assert problems == ["eksik kolonlar: data_type, data_time"]

    _, problems = drill.inspect_file(good, digest, None, columns)
    assert problems == ["beklenen satır sayısı yok (archive_state ve manifest.json boş)"]


def _settings(tmp_path: Path) -> ArchiveSettings:
    config = tmp_path / "rclone.conf"
    config.touch()
    return ArchiveSettings(
        _env_file=None, b2_remote=str(tmp_path / "remote"), download_remote=str(tmp_path / "remote"),
        rclone_bin=RCLONE or "rclone", rclone_config=str(config),
    )


def _remote_file(tmp_path: Path) -> Path:
    remote = tmp_path / "remote"
    return Path(arc_cfg.remote_dir_for(str(remote), drill.TABLE, HOUR)) / arc_cfg.parquet_name(drill.TABLE, HOUR)


@asynccontextmanager
async def _no_session():
    yield None


@pytest.fixture
def candidates(monkeypatch):
    box: list[drill.Candidate] = []

    async def load(session):
        return list(box)

    async def load_hour(session, hour):
        return next((c for c in box if c.hour == hour), None)

    monkeypatch.setattr(drill, "load_candidates", load)
    monkeypatch.setattr(drill, "load_hour", load_hour)
    return box


class Events:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    async def __call__(self, level: str, title: str, detail: str) -> None:
        self.sent.append((level, title, detail))


@needs_rclone
async def test_drill_downloads_from_download_remote_and_verifies(tmp_path, candidates, fake_redis):
    path = _write_hour(_remote_file(tmp_path), rows=120)
    candidates.append(drill.Candidate(HOUR, "cleaned", sha256_file(path), 120))
    await fake_redis.set(FAILURES_KEY, "1")
    breaker = DownloadBreaker(fake_redis, NOW)
    work = tmp_path / "work"

    result = await drill.run_drill(_no_session, _settings(tmp_path), NOW, breaker=breaker, tmp_root=str(work))
    assert result.outcome == drill.OK, result.problems
    assert (result.rows, result.expected_rows, result.rows_source) == (120, 120, "archive_state")
    assert result.remote_path == str(path)
    assert list(work.iterdir()) == []  # geçici dizin silindi
    assert FAILURES_KEY not in fake_redis.data  # başarı devre kesiciyi sıfırlar


@needs_rclone
async def test_drill_falls_back_to_remote_manifest_for_row_count(tmp_path, candidates):
    path = _write_hour(_remote_file(tmp_path), rows=30)
    (path.parent / "manifest.json").write_text('{"row_count": 31}')
    candidates.append(drill.Candidate(HOUR, "verified", sha256_file(path), None))
    result = await drill.run_drill(_no_session, _settings(tmp_path), NOW, hour=HOUR)
    assert result.outcome == drill.MISMATCH and result.rows_source == "manifest.json"
    assert result.problems == ["satır sayısı 30, beklenen 31"]


@needs_rclone
async def test_drill_missing_object_is_a_mismatch_not_a_path_failure(tmp_path, candidates, fake_redis):
    candidates.append(drill.Candidate(HOUR, "cleaned", "a" * 64, 10))
    breaker = DownloadBreaker(fake_redis, NOW)
    result = await drill.run_drill(_no_session, _settings(tmp_path), NOW, breaker=breaker)
    assert result.outcome == drill.MISMATCH
    assert result.problems == [f"B2'de nesne yok: {_remote_file(tmp_path)}"]
    assert FAILURES_KEY not in fake_redis.data


async def test_drill_skips_when_breaker_is_open_or_quota(tmp_path, candidates, fake_redis, monkeypatch):
    candidates.append(drill.Candidate(HOUR, "cleaned", "a" * 64, 10))
    events = Events()
    breaker = DownloadBreaker(fake_redis, NOW, events)

    def quota_copy(settings, remote_path, dest, timeout):
        raise RcloneError("rclone copyto başarısız (exit 1)", 1, "api error AccessDenied: (Class B) cap exceeded")

    monkeypatch.setattr(drill, "copy_file", quota_copy)
    result = await drill.run_drill(_no_session, _settings(tmp_path), NOW, breaker=breaker)
    assert result.outcome == drill.SKIPPED and result.reason.startswith("indirme başarısız (kota)")
    assert events.sent[-1][1] == "B2 günlük kotası doldu"
    assert await breaker.open_reason() == QUOTA

    skipped = await drill.run_drill(_no_session, _settings(tmp_path), NOW, breaker=breaker)
    assert skipped.outcome == drill.SKIPPED
    assert skipped.reason == "B2 indirme yolu 2026-12-21 00:00 UTC'ye kadar kapalı (kota)"


async def test_drill_without_candidates_or_with_unknown_hour(tmp_path, candidates):
    result = await drill.run_drill(_no_session, _settings(tmp_path), NOW)
    assert result.outcome == drill.SKIPPED and "verified/cleaned saat yok" in result.reason
    with pytest.raises(ValueError):
        await drill.run_drill(_no_session, _settings(tmp_path), NOW, hour=HOUR)


async def test_dry_run_only_plans(tmp_path, candidates, monkeypatch):
    candidates.append(drill.Candidate(HOUR, "cleaned", "a" * 64, 10))

    def no_copy(*args, **kwargs):
        raise AssertionError("dry-run indirmemeli")

    monkeypatch.setattr(drill, "copy_file", no_copy)
    result = await drill.run_drill(_no_session, _settings(tmp_path), NOW, dry_run=True)
    assert result.outcome == drill.PLANNED and result.remote_path == str(_remote_file(tmp_path))
    assert "indirilecekti" in result.line()


async def test_three_skips_in_a_row_warn_and_success_resolves(fake_redis, notifier):
    alerts = AlertManager(fake_redis, notifier, clock=lambda: NOW)
    skipped = drill.DrillResult(drill.SKIPPED, reason="B2 indirme yolu kapalı (ağ)")
    for day in range(2):
        await drill.record_outcome(fake_redis, skipped, NOW + timedelta(days=day), alerts)
    assert notifier.sent == []
    await drill.record_outcome(fake_redis, skipped, NOW + timedelta(days=2), alerts)
    assert len(notifier.sent) == 1 and "Geri yükleme tatbikatı yapılamıyor" in notifier.sent[0]
    assert "3 gündür" in notifier.sent[0]

    ok = drill.DrillResult(drill.OK, drill.Candidate(HOUR, "cleaned", "a", 1), rows=1, seconds=1.0, size_bytes=1)
    done = NOW + timedelta(days=3)
    await drill.record_outcome(fake_redis, ok, done, alerts)
    assert fake_redis.data[drill.LAST_OK_KEY] == done.isoformat()
    assert drill.SKIPS_KEY not in fake_redis.data
    assert notifier.sent[-1].startswith("✅ Düzeldi: Geri yükleme tatbikatı yapılamıyor")


async def test_mismatch_sends_one_critical_with_the_rerun_command(fake_redis, notifier):
    alerts = AlertManager(fake_redis, notifier, clock=lambda: NOW)
    bad = drill.DrillResult(drill.MISMATCH, drill.Candidate(HOUR, "cleaned", "a", 1),
                            remote_path="b2s3:x/y.parquet", problems=["sha256 tutmuyor: …"])
    await drill.record_outcome(fake_redis, bad, NOW, alerts)
    [message] = notifier.sent
    assert "Geri yükleme tatbikatı başarısız" in message and "sha256 tutmuyor" in message
    assert "restore_drill --hour 2026-12-01T11:00" in message
    assert drill.LAST_OK_KEY not in fake_redis.data


async def test_cli_records_without_alerts_and_does_not_count_skips(fake_redis):
    skipped = drill.DrillResult(drill.SKIPPED, reason="x")
    await drill.record_outcome(fake_redis, skipped, NOW)
    assert drill.SKIPS_KEY not in fake_redis.data and drill.LAST_RESULT_KEY in fake_redis.data


def test_parse_hour_treats_naive_as_utc():
    assert drill._parse_hour("2026-12-10T11:00") == datetime(2026, 12, 10, 11, tzinfo=UTC)
    assert drill._parse_hour("2026-12-10T14:30+03:00") == datetime(2026, 12, 10, 11, tzinfo=UTC)


def test_cli_dry_run_exit_code(monkeypatch, capsys):
    async def planned(*args, **kwargs):
        return drill.DrillResult(drill.PLANNED, drill.Candidate(HOUR, "cleaned", "a" * 64, 10), remote_path="r")

    monkeypatch.setattr(drill, "run_drill", planned)
    assert drill.main(["--dry-run"]) == 0
    assert "dry-run: 2026-12-01 11:00 UTC (cleaned) indirilecekti ← r" in capsys.readouterr().out
