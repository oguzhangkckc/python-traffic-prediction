"""Heartbeat decorator'ı, TKM metrikleri ve JOB_REGISTRY ad kararlılığı."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from src.services import job_heartbeat
from src.services.job_heartbeat import (
    FAILING_SINCE_KEY,
    LAST_ERR_KEY,
    LAST_OK_KEY,
    mark_worker_started,
    read_heartbeats,
    read_worker_started,
    with_heartbeat,
)
from src.services.tkm_metrics import (
    COUNTS_KEY,
    LAST_COLLECTED_KEY,
    read_snapshot,
    record_collection,
)

NOW = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)

# Faz 1 öncesi ARQ'ya kayıtlı job adları; değişirse cron kimlikleri ve Redis anahtarları değişir.
PRE_FAZ1_JOBS = [
    "generate_predictions",
    "collect_weather",
    "collect_segment_traffic",
    "sync_tunnel_segments",
    "sync_segment_geometry",
    "archive_segment_traffic",
    "cleanup_archived_data",
    "write_daily_manifest",
    "backup_schema_metadata",
]


@pytest.fixture
def hb_redis(fake_redis, monkeypatch):
    async def getter():
        return fake_redis

    monkeypatch.setattr(job_heartbeat, "redis_getter", getter)
    return fake_redis


async def sample_job(ctx: dict, value=None):
    """örnek job"""
    if isinstance(value, Exception):
        raise value
    return value


def test_wraps_preserves_identity():
    wrapped = with_heartbeat(sample_job)
    assert wrapped.__name__ == "sample_job"
    assert wrapped.__qualname__ == "sample_job"
    assert wrapped.__module__ == sample_job.__module__
    assert wrapped.__doc__ == "örnek job"


async def test_success_records_last_ok(hb_redis):
    assert await with_heartbeat(sample_job)({}, "sonuç") == "sonuç"
    payload = json.loads(hb_redis.data[LAST_OK_KEY.format("sample_job")])
    assert "at" in payload and payload["duration_s"] >= 0
    assert LAST_ERR_KEY.format("sample_job") not in hb_redis.data


async def test_none_result_counts_as_success(hb_redis):
    assert await with_heartbeat(sample_job)({}) is None
    assert LAST_OK_KEY.format("sample_job") in hb_redis.data


async def test_false_result_records_error(hb_redis):
    assert await with_heartbeat(sample_job)({}, False) is False
    payload = json.loads(hb_redis.data[LAST_ERR_KEY.format("sample_job")])
    assert "False" in payload["error"]
    assert LAST_OK_KEY.format("sample_job") not in hb_redis.data


async def test_exception_recorded_and_reraised(hb_redis):
    with pytest.raises(RuntimeError, match="patladı"):
        await with_heartbeat(sample_job)({}, RuntimeError("patladı" + "x" * 500))
    payload = json.loads(hb_redis.data[LAST_ERR_KEY.format("sample_job")])
    assert payload["error"].startswith("RuntimeError: patladı")
    assert len(payload["error"]) <= 300


async def test_redis_failure_does_not_break_job(hb_redis):
    hb_redis.fail = True
    assert await with_heartbeat(sample_job)({}, 7) == 7
    with pytest.raises(ValueError):
        await with_heartbeat(sample_job)({}, ValueError("x"))


async def test_read_heartbeats_and_worker_start(fake_redis):
    await job_heartbeat.record_job_result(fake_redis, "a", True, 1.0, now=NOW)
    await job_heartbeat.record_job_result(fake_redis, "a", False, 1.0, "e", now=NOW + timedelta(minutes=1))
    await mark_worker_started(fake_redis, NOW)
    beats = await read_heartbeats(fake_redis, ["a", "b"])
    assert beats == {
        "a": (NOW, NOW + timedelta(minutes=1), NOW + timedelta(minutes=1)),
        "b": (None, None, None),
    }
    assert beats["a"].failing_since == NOW + timedelta(minutes=1)
    assert await read_worker_started(fake_redis) == NOW


async def test_failing_since_keeps_first_failure_and_clears_on_success(fake_redis):
    key = FAILING_SINCE_KEY.format("a")
    await job_heartbeat.record_job_result(fake_redis, "a", False, 1.0, "e1", now=NOW)
    await job_heartbeat.record_job_result(fake_redis, "a", False, 1.0, "e2", now=NOW + timedelta(days=2))
    assert fake_redis.data[key] == NOW.isoformat()  # NX: ilk başarısızlık korunur
    assert fake_redis.ttl[key] == job_heartbeat.HEARTBEAT_TTL_SECONDS
    await job_heartbeat.record_job_result(fake_redis, "a", True, 1.0, now=NOW + timedelta(days=3))
    assert key not in fake_redis.data
    assert (await read_heartbeats(fake_redis, ["a"]))["a"].failing_since is None


async def test_wrapper_sets_and_clears_failing_since(hb_redis):
    key = FAILING_SINCE_KEY.format("sample_job")
    await with_heartbeat(sample_job)({}, False)
    first = hb_redis.data[key]
    with pytest.raises(RuntimeError):
        await with_heartbeat(sample_job)({}, RuntimeError("x"))
    assert hb_redis.data[key] == first
    await with_heartbeat(sample_job)({}, "ok")
    assert key not in hb_redis.data


# ── JOB_REGISTRY ──────────────────────────────────────────────────────────────

def test_registry_names_unchanged_and_wrapped():
    from src.services.job_manager import JOB_REGISTRY, UnifiedWorkerSettings

    names = list(JOB_REGISTRY)
    assert names[: len(PRE_FAZ1_JOBS)] == PRE_FAZ1_JOBS
    assert names[len(PRE_FAZ1_JOBS):] == [
        "monitor_system", "daily_summary", "refresh_calendar_overrides",
        "aggregate_segment_bins", "materialize_location_measurements",
        "backfill_location_measurements", "export_daily_segment_bins",
        "enforce_retention_backstop", "recover_archive", "sync_location_segments", "restore_drill",
        "retrain_location_models", "compute_forecast_metrics",
        "generate_segment_forecasts", "evaluate_segment_forecasts", "refresh_segment_profile",
    ]
    for name, job in JOB_REGISTRY.items():
        assert job.name == name
        assert job.fn.__qualname__ == name
        assert job.cron_job.name == f"cron:{name}"
        assert job.cron_job.coroutine is job.fn
        assert hasattr(job.fn, "__wrapped__"), f"{name} heartbeat ile sarılmamış"
        assert job.max_silence > timedelta(0)
    # cron olmayan, kuyruğa atılan job'lar (açılış toparlamaları + segment artefakt yedeği)
    from src.services.location_worker import STARTUP_CATCHUP_JOB
    from src.services.segment_forecast_worker import BACKUP_JOB, STARTUP_JOB

    assert [f.__qualname__ for f in UnifiedWorkerSettings.functions] == [
        *names, STARTUP_CATCHUP_JOB, STARTUP_JOB, BACKUP_JOB,
    ]
    assert [c.name for c in UnifiedWorkerSettings.cron_jobs] == [f"cron:{n}" for n in names]


def test_max_silence_values():
    from src.services.job_manager import JOB_REGISTRY

    silence = {name: job.max_silence for name, job in JOB_REGISTRY.items()}
    assert silence["collect_segment_traffic"] >= timedelta(minutes=10)
    assert silence["archive_segment_traffic"] == timedelta(hours=3)
    assert silence["generate_predictions"] == timedelta(hours=2)
    assert silence["write_daily_manifest"] == timedelta(hours=26)
    assert silence["backup_schema_metadata"] == timedelta(days=8)
    assert silence["aggregate_segment_bins"] == timedelta(minutes=30)
    assert silence["materialize_location_measurements"] == timedelta(hours=3)
    assert silence["backfill_location_measurements"] == timedelta(hours=3)
    assert silence["export_daily_segment_bins"] == timedelta(hours=26)
    assert silence["enforce_retention_backstop"] == timedelta(hours=3)
    assert silence["recover_archive"] == timedelta(hours=3)
    assert silence["sync_location_segments"] == timedelta(hours=26)
    assert silence["restore_drill"] == timedelta(hours=26)
    assert silence["retrain_location_models"] == timedelta(days=8)
    assert silence["compute_forecast_metrics"] == timedelta(hours=26)
    assert silence["generate_segment_forecasts"] == timedelta(minutes=45)
    assert silence["evaluate_segment_forecasts"] == timedelta(hours=3)
    assert silence["refresh_segment_profile"] == timedelta(days=8)


def test_location_jobs_schedule():
    from src.services.job_manager import JOB_REGISTRY

    def minutes(name):
        return JOB_REGISTRY[name].cron_job.minute

    assert minutes("aggregate_segment_bins") == {1, 16, 31, 46}
    assert minutes("materialize_location_measurements") == 5
    assert minutes("backfill_location_measurements") == 25
    # tahmin, :05'te yazılan ölçümden sonra koşmalı
    assert minutes("generate_predictions") > minutes("materialize_location_measurements")
    export = JOB_REGISTRY["export_daily_segment_bins"].cron_job
    assert (export.hour, export.minute) == (0, 40)
    geometry = JOB_REGISTRY["sync_segment_geometry"].cron_job
    guard = JOB_REGISTRY["sync_location_segments"].cron_job
    assert (guard.hour, guard.minute, guard.weekday) == (5, 0, None)
    assert guard.hour > geometry.hour


def test_model_jobs_schedule():
    from src.services.job_manager import JOB_REGISTRY

    retrain = JOB_REGISTRY["retrain_location_models"].cron_job
    assert (retrain.weekday, retrain.hour, retrain.minute) == (6, 2, 0)
    assert retrain.timeout_s == 3600
    # Pazar 03:00 tablo yedeği yeni sürümlerin registry satırlarını da alır
    backup = JOB_REGISTRY["backup_schema_metadata"].cron_job
    assert (backup.weekday, backup.hour) == (6, 3) and retrain.hour < backup.hour
    metrics = JOB_REGISTRY["compute_forecast_metrics"].cron_job
    summary = JOB_REGISTRY["daily_summary"].cron_job
    assert (metrics.hour, metrics.minute) == (5, 15) and metrics.hour < summary.hour


def test_segment_forecast_jobs_schedule():
    from src.services.job_manager import JOB_REGISTRY

    generate = JOB_REGISTRY["generate_segment_forecasts"].cron_job
    aggregate = JOB_REGISTRY["aggregate_segment_bins"].cron_job
    assert generate.minute == {3, 18, 33, 48}
    # tahmin, bin'i yazan aggregate'ten 2 dk sonra koşar
    assert {m - 2 for m in generate.minute} == aggregate.minute
    assert JOB_REGISTRY["evaluate_segment_forecasts"].cron_job.minute == 52
    profile = JOB_REGISTRY["refresh_segment_profile"].cron_job
    assert (profile.weekday, profile.hour, profile.minute) == (0, 2, 40)
    retrain = JOB_REGISTRY["retrain_location_models"].cron_job
    assert profile.weekday != retrain.weekday


# ── TKM metrikleri ────────────────────────────────────────────────────────────

async def test_record_collection_and_snapshot(fake_redis):
    data_date = datetime(2026, 12, 16, 11, 55)
    for i in range(5):
        await record_collection(fake_redis, 12000 + i, 3, data_date, now=NOW + timedelta(minutes=i))
    snapshot = await read_snapshot(fake_redis, NOW + timedelta(minutes=5))
    assert snapshot.last_count == 12004 and snapshot.last_skipped == 3
    assert snapshot.counts_24h == [12000, 12001, 12002, 12003, 12004]
    assert snapshot.median_24h == 12002
    assert snapshot.data_date_changed_at == NOW  # Date hiç değişmedi
    assert snapshot.last_collected_at == NOW + timedelta(minutes=4)


async def test_data_date_change_tracked(fake_redis):
    await record_collection(fake_redis, 1, 0, datetime(2026, 12, 16, 11, 55), now=NOW)
    await record_collection(fake_redis, 1, 0, datetime(2026, 12, 16, 12, 0), now=NOW + timedelta(minutes=5))
    snapshot = await read_snapshot(fake_redis, NOW + timedelta(minutes=5))
    assert snapshot.data_date_changed_at == NOW + timedelta(minutes=5)


async def test_counts_window_trimmed_to_24h(fake_redis):
    await record_collection(fake_redis, 100, 0, None, now=NOW - timedelta(hours=25))
    await record_collection(fake_redis, 200, 0, None, now=NOW)
    assert len(fake_redis.data[COUNTS_KEY]) == 1
    assert (await read_snapshot(fake_redis, NOW)).counts_24h == [200]


async def test_unsaved_collection_does_not_refresh_last_collected(fake_redis):
    await record_collection(fake_redis, 12000, 0, None, now=NOW)
    await record_collection(fake_redis, 0, 0, None, now=NOW + timedelta(minutes=5), saved=False)
    assert fake_redis.data[LAST_COLLECTED_KEY] == NOW.isoformat()
    snapshot = await read_snapshot(fake_redis, NOW + timedelta(minutes=5))
    assert snapshot.last_count == 0
    # Boş tur kapsama/medyan serisine girmez
    assert snapshot.counts_24h == [12000]
