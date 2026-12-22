"""Faz 6a: segment tahmininin canlıya alınması — sunum seçimi, parça günler, manifest, worker yardımcıları,
monitor kontrolleri ve /segments/forecast endpoint'leri (DB / ağ gerektirmez)."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.infrastructure.notify.base import Level
from src.segment_forecast.calendar import calendar_arrays
from src.segment_forecast.evaluate import (
    class_metrics,
    evaluate_horizon,
    format_report,
    macro_f1,
    peak_mask,
    select_serving,
)
from src.segment_forecast.store import BinStore
from src.services import segment_forecast_worker as sfw
from src.services.monitor_checks import check_redis_memory, check_segment_model

BM = 15
UTC = timezone.utc


# ── takvim ──────────────────────────────────────────────────────────────────

def test_holidays_and_religious_arife_are_sunday_in_profile_calendar():
    days = ["2026-05-26", "2026-05-27", "2026-10-28", "2026-10-29", "2026-12-15"]
    idx = pd.DatetimeIndex([pd.Timestamp(f"{d}T09:00Z") for d in days])  # yerel 12:00
    cal = calendar_arrays(idx, BM)
    # Kurban arifesi + bayram → 6; 28 Ekim (Cumhuriyet arifesi) Faz 5b kuralıyla Pazar sayılmaz; sıradan Salı aynen
    assert cal["dow"].tolist() == [6, 6, 2, 6, 1]
    assert cal["dow_raw"].tolist() == [1, 2, 2, 3, 1]
    assert cal["half_day"].tolist() == [1, 0, 1, 0, 0]
    assert cal["daytype"].tolist() == [2, 2, 0, 2, 0]


# ── değerlendirme ve sunum seçimi ───────────────────────────────────────────

def test_macro_f1_matches_hand_computation():
    p, t = np.array([1, 1, 2, 3]), np.array([1, 2, 2, 4])
    # F1: sınıf1 2/3, sınıf2 2/3, sınıf3 0, sınıf4 0
    assert macro_f1(p, t) == pytest.approx(1 / 3, abs=1e-4)
    assert macro_f1(np.array([], int), np.array([], int)) is None
    assert class_metrics(p, t)["macro_f1"] == pytest.approx(1 / 3, abs=1e-4)


def _m(model, persistence, profile):
    return {"model": {"mae_kmh": model}, "persistence": {"mae_kmh": persistence}, "profile": {"mae_kmh": profile}}


def test_select_serving_requires_two_percent_gain_over_best_baseline():
    sel = select_serving({
        "15": _m(3.00, 3.50, 4.00),    # %14 iyi → model
        "30": _m(3.45, 3.50, 4.00),    # %1,4 → persistence
        "60": _m(3.80, 4.50, 3.79),    # profilden kötü → profil
        "120": _m(None, 4.0, 3.9),     # model ölçülemedi → en iyi baseline
        "180": _m(3.0, None, None),    # baseline yok → model
        "360": _m(3.42, 3.50, 9.0),    # %2,3 → model
    })
    assert {h: v["kind"] for h, v in sel.items()} == {
        "15": "model", "30": "persistence", "60": "profile", "120": "profile", "180": "model", "360": "model",
    }
    assert sel["30"]["best_baseline"] == "persistence" and sel["30"]["mae_kmh"] == 3.50
    assert sel["30"]["model_mae_kmh"] == 3.45 and sel["30"]["gain_vs_best_baseline"] == pytest.approx(0.0143, abs=1e-4)
    assert sel["60"]["gain_vs_best_baseline"] < 0
    assert select_serving({"15": _m(3.3, 3.5, 4.0)}, min_gain=0.1)["15"]["kind"] == "persistence"


def test_peak_mask_is_weekday_only_when_dow_given():
    slots = np.array([8 * 4, 8 * 4, 12 * 4, 18 * 4, 20 * 4])  # 08:00, 08:00, 12:00, 18:00, 20:00
    dow = np.array([2, 6, 2, 4, 1])
    assert peak_mask(slots, BM).tolist() == [True, True, False, True, False]
    assert peak_mask(slots, BM, dow).tolist() == [True, False, False, True, False]


def test_evaluate_horizon_jam_is_class_4_and_5_and_peak_slices():
    # 3 (Akıcı) yoğun değil; 4 (Yoğun) ve 5 (Çok Yoğun) yoğun
    true = np.array([60.0, 50.0, 20.0, 8.0])
    true_cls = np.array([1, 3, 4, 5])
    pred = {"model": np.array([58.0, 50.0, 25.0, 11.0]), "persistence": np.array([60.0, 40.0, 30.0, 8.0])}
    pred_cls = {"model": np.array([1, 3, 3, 4]), "persistence": np.array([1, 2, 3, 5])}
    slots = np.array([8 * 4, 12 * 4, 8 * 4, 18 * 4])
    out = evaluate_horizon(pred, pred_cls, true, true_cls, slots, np.arange(4), BM, dow_t=np.array([0, 0, 6, 1]))
    m = out["model"]
    assert (m["free_n"], m["jam_n"], m["peak_n"]) == (2, 2, 2)
    assert m["free_mae_kmh"] == pytest.approx(1.0) and m["jam_mae_kmh"] == pytest.approx(4.0)
    assert m["peak_mae_kmh"] == pytest.approx(2.5)  # satır 0 (Pzt 08) + satır 3 (Sal 18); Pazar 08 hariç
    assert out["persistence"]["jam_mae_kmh"] == pytest.approx(5.0)
    assert m["skill_vs_best_baseline"] == pytest.approx(1 - 2.5 / 5.0)
    assert m["jam_share_true"] == pytest.approx(0.5)
    assert (m["jam_precision"], m["jam_recall"]) == (pytest.approx(1.0), pytest.approx(0.5))


def test_report_has_required_sections_and_serving_column():
    metrics = {
        "15": {n: {"mae_kmh": v, "class_acc": 0.8, "macro_f1": 0.6, "peak_mae_kmh": v + 1, "peak_n": 1200,
                   "free_mae_kmh": v - 0.5, "jam_mae_kmh": v + 3, "free_n": 900, "jam_n": 100}
               for n, v in {"model": 2.8, "persistence": 3.0, "profile": 3.8}.items()},
    }
    meta = {
        "version": "v1", "horizons_min": [15], "data_start": "2026-11-15T00:00:00+00:00",
        "data_end": "2026-12-21T00:00:00+00:00", "train_start": "2026-11-15T00:00:00+00:00",
        "val_start": "2026-12-07T00:00:00+00:00", "test_start": "2026-12-14T00:00:00+00:00",
        "train_days": 22, "train_origin_days": 13, "min_history_days": 8, "n_segments": 13534,
        "excluded_days": [{"day": "2026-11-14", "hours": 13}], "min_day_hours": 20, "train_seconds": 1500,
        "peak_rss_mb": 6100, "bin_minutes": 15, "serving": select_serving(metrics), "jam_min_class": 4,
    }
    md = format_report(metrics, meta)
    for needle in ("Ufuk bazında MAE", "Sınıf doğruluğu ve makro-F1", "Yoğun saatler (hafta içi 07–10 ve 17–20, TR)",
                   "Yoğun olmayan (gerçek sınıf 1–3) ve yoğun (gerçek sınıf 4–5)", "2026-11-14 (13 saat)",
                   "22 gün", "13534 segment", "25.0 dk", "6100 MB", "2026-12-14 → 2026-12-20",
                   "1 Serbest · 2 Açık · 3 Akıcı · 4 Yoğun · 5 Çok Yoğun"):
        assert needle in md, needle
    # jam_min_class'ı olmayan eski artefakt meta'sı ≥ 3 tanımıyla hesaplandı; başlık onu söylemeli
    old = format_report(metrics, {k: v for k, v in meta.items() if k != "jam_min_class"})
    assert "Yoğun olmayan (gerçek sınıf 1–2) ve yoğun (gerçek sınıf 3–5)" in old
    assert "| 15 dk | 2.80 | 3.00 | 3.80 | %6.7 | model |" in md
    assert "| 15 dk | 3.80 | 4.00 | 4.80 | 1.200 |" in md
    assert "%10.0 |" in md  # yoğun payı 100 / 1000


# ── eğitim: parça günler, manifest, sunum türleri ───────────────────────────

@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    from src.segment_forecast.ingest import ingest_local
    from src.segment_forecast.model import TrainConfig, train
    from src.segment_forecast.synthetic import generate_archive

    tmp = tmp_path_factory.mktemp("segfc")
    generate_archive(tmp / "arch", date(2026, 10, 5), 26, n_segments=40, snapshot_minutes=5, seed=3)
    store = BinStore(tmp / "bins")
    ingest_local(tmp / "arch", store, date(2026, 10, 4), date(2026, 10, 30), BM)
    partial = date(2026, 10, 20)
    table = pq.read_table(store.day_path(partial))
    store.write_day(partial, table.filter(pc.less(pc.hour(table.column("bin_start")), 10)))
    cfg = TrainConfig(horizons_min=[15, 60], test_days=3, val_days=3, max_train_rows=40_000, learning_rate=0.2,
                      num_leaves=15, max_rounds=60, early_stopping=10, refit=False)
    art, metrics = train(store, tmp / "models", cfg, str(tmp / "arch" / "segment_geometry.json"),
                         start=pd.Timestamp("2026-10-04T21:00Z"), end=pd.Timestamp("2026-10-30T21:00Z"),
                         version="t1")
    return SimpleNamespace(root=tmp / "models", store=store, art=art, metrics=metrics, partial=partial)


def test_training_excludes_partial_days_and_records_selection(trained):
    meta = json.loads((trained.root / "t1" / "meta.json").read_text())
    excluded = {d["day"]: d["hours"] for d in meta["excluded_days"]}
    assert excluded == {"2026-10-04": 3, "2026-10-20": 10}
    assert meta["min_day_hours"] == 20 and meta["train_days"] > 0 and meta["train_origin_days"] > 0
    assert pd.Timestamp(meta["data_start"]) == pd.Timestamp("2026-10-05T00:00Z")  # baştaki parça gün kırpıldı
    assert set(meta["serving"]) == {"15", "60"}
    assert {v["kind"] for v in meta["serving"].values()} <= {"model", "persistence", "profile"}
    assert meta["peak_rss_mb"] > 0
    report = (trained.root / "t1" / "report.md").read_text()
    assert "2026-10-20 (10 saat)" in report and "Yoğun saatler" in report


def test_partial_day_bounds_trim_edges_and_mask_inner_days(trained):
    from src.segment_forecast.model import _full_day_bounds

    start, end, partial, inner = _full_day_bounds(trained.store, pd.Timestamp("2026-10-04T21:00Z"),
                                                  pd.Timestamp("2026-10-30T21:00Z"), 20)
    assert start == pd.Timestamp("2026-10-05T00:00Z") and end == pd.Timestamp("2026-10-30T21:00Z")
    assert partial == {date(2026, 10, 4): 3, date(2026, 10, 20): 10}
    assert inner == {date(2026, 10, 20): 10}


def test_manifest_verify_and_activate(trained, tmp_path):
    import shutil

    from src.segment_forecast import cli
    from src.segment_forecast.model import activate_version, verify_manifest

    root = tmp_path / "models"
    shutil.copytree(trained.root, root)
    assert (root / "LATEST").read_text() == "t1"
    assert verify_manifest(root / "t1") == []
    cli.main(["verify-artifact", "--version", "t1", "--models-dir", str(root)])

    shutil.copytree(root / "t1", root / "t2")
    (root / "t2" / "model_h15.txt").write_text("bozuk")
    problems = activate_version(root, "t2")
    assert problems and problems[0].startswith("model_h15.txt: boyut")
    assert (root / "LATEST").read_text() == "t1"
    with pytest.raises(SystemExit) as exc:
        cli.main(["activate", "--version", "t2", "--models-dir", str(root)])
    assert exc.value.code == 1
    assert activate_version(root, "yok") == [f"{root / 'yok'}: meta.json yok"]

    (root / "t2" / "model_h15.txt").write_bytes((root / "t1" / "model_h15.txt").read_bytes())
    assert activate_version(root, "t2") == []
    assert (root / "LATEST").read_text() == "t2"


def test_served_kinds_and_lazy_boosters(trained):
    from src.segment_forecast.inference import SegmentForecaster
    from src.segment_forecast.model import RATIO_MAX
    from src.segment_forecast.store import load_panel

    fc = SegmentForecaster.load(trained.root)
    end = pd.Timestamp("2026-10-30T12:00Z")
    panel = load_panel(trained.store, end - pd.Timedelta(minutes=BM * fc.history_bins_needed()), end, BM,
                       seg_ids=fc.seg_ids)
    fc.serving = {15: "persistence", 60: "profile"}
    res = fc.predict(panel)
    assert res.served == {15: "persistence", 60: "profile"}
    assert dict.__len__(fc.art.boosters) == 0  # baseline sunulan ufkun modeli diskten hiç yüklenmez
    last = panel.speed[:, -1]
    ok = np.isfinite(last) & (last / fc.art.statics.ff <= RATIO_MAX)
    assert ok.any()
    np.testing.assert_allclose(res.speed_kmh[15][ok], last[ok], rtol=1e-4)

    fc.serving = {15: "model"}
    res = fc.predict(panel)
    assert res.served == {15: "model", 60: "model"}
    assert sorted(dict.keys(fc.art.boosters)) == [15, 60]


def test_profile_refresh_skips_partial_days_and_keeps_manifest_valid(trained, tmp_path):
    import shutil

    from src.segment_forecast.inference import SegmentForecaster
    from src.segment_forecast.model import verify_manifest

    root = tmp_path / "models"
    shutil.copytree(trained.root, root)
    fc = SegmentForecaster.load(root)
    info = fc.refresh_profile(trained.store, pd.Timestamp("2026-10-30T00:00Z"), 26, chunk_rows=16)
    assert info["excluded_days"] == 2  # 10-04 (3 saat) ve 10-20 (10 saat)
    fc.save_profile(root)
    assert (root / "t1" / "profile.prev.npz").exists()
    assert verify_manifest(root / "t1") == []


# ── worker yardımcıları ─────────────────────────────────────────────────────

def _t(h, m=0):
    return datetime(2026, 12, 21, h, m, tzinfo=UTC)


def test_missing_hour_spans_merges_consecutive_hours():
    assert sfw.missing_hour_spans({0, 1, 5}, _t(0), _t(8)) == [(_t(2), _t(5)), (_t(6), _t(8))]
    assert sfw.missing_hour_spans({0, 1, 5}, _t(2, 30), _t(6, 15)) == [(_t(2, 30), _t(5)), (_t(6), _t(6, 15))]
    assert sfw.missing_hour_spans(set(range(24)), _t(0), _t(23, 45)) == []


def test_run_blob_roundtrip_keeps_version_and_served():
    res = SimpleNamespace(
        seg_ids=np.array([7, 9]), horizons_min=[15, 60], version="v3",
        speed_kmh={15: np.array([41.24, 12.5]), 60: np.array([38.0, 20.0])},
        congestion_class={15: np.array([2, 4]), 60: np.array([2, 3])},
        served={15: "model", 60: "persistence"}, classes=(1, 2, 3, 4, 5),
    )
    run = sfw._decode_run(sfw._encode_run(res))
    assert run["classes"].tolist() == [1, 2, 3, 4, 5]
    assert run["seg_ids"].tolist() == [7, 9] and run["horizons"].tolist() == [15, 60]
    assert str(run["version"]) == "v3" and run["served"].tolist() == ["model", "persistence"]
    assert run["cls"][1].tolist() == [2, 3]
    np.testing.assert_allclose(run["speed"][0], [41.24, 12.5], atol=0.05)


def test_metrics_row_aggregates_hour_with_jam_and_persistence():
    j = pd.DataFrame({"speed": [50.0, 30.0, 12.0], "cls": [1, 2, 4],
                      "speed_kmh": [52.0, 26.0, 10.0], "congestion_class": [1, 3, 4]})
    pj = pd.DataFrame({"p": [55.0, 40.0, 10.0], "speed_kmh": [52.0, 26.0, 10.0], "congestion_class": [1, 3, 4]})
    row = sfw.metrics_row(j, pj)
    assert row["n"] == 3 and row["mae"] == pytest.approx(8 / 3, abs=1e-4)
    assert row["acc"] == pytest.approx(2 / 3, abs=1e-4)
    assert row["jn"] == 1 and row["jmae"] == pytest.approx(2.0)  # yalnız sınıf 4; 3 (Akıcı) yoğun değil
    assert row["pmae"] == pytest.approx(17 / 3, abs=1e-4) and row["pjmae"] == pytest.approx(0.0)
    assert sfw.metrics_row(j, pd.DataFrame())["pmae"] is None


def test_backtest_summary_from_meta():
    meta = {"metrics": {"15": _m(2.8, 3.0, 3.8)}, "serving": {"15": {"kind": "model"}, "60": {"kind": "profile"}}}
    out = sfw.backtest_summary(meta, [15, 60])
    assert out["15"]["served"] == "model" and out["15"]["mae_kmh"] == {"model": 2.8, "persistence": 3.0, "profile": 3.8}
    assert out["60"]["served"] == "profile" and out["60"]["mae_kmh"]["model"] is None


def test_active_version_requires_meta(tmp_path):
    assert sfw.active_version(tmp_path) is None
    (tmp_path / "LATEST").write_text("v1\n")
    assert sfw.active_version(tmp_path) is None
    (tmp_path / "v1").mkdir()
    (tmp_path / "v1" / "meta.json").write_text("{}")
    assert sfw.active_version(tmp_path) == "v1"


def _worker_settings(tmp_path, *, archive_enabled=True):
    from config.settings import ArchiveSettings, NotifySettings, SegmentForecastSettings

    return SimpleNamespace(
        segment_forecast=SegmentForecastSettings(_env_file=None, artifacts_dir=str(tmp_path)),
        archive=ArchiveSettings(_env_file=None, enabled=archive_enabled, b2_remote="b2:bucket"),
        notify=NotifySettings(_env_file=None),
    )


@pytest.fixture
def worker_env(tmp_path, fake_redis, monkeypatch):
    settings = _worker_settings(tmp_path)

    async def redis_getter():
        return fake_redis

    monkeypatch.setattr("config.settings.get_settings", lambda: settings)
    monkeypatch.setattr("src.infrastructure.cache.redis_manager.get_redis", redis_getter)
    monkeypatch.setattr(sfw, "_forecaster", None)
    monkeypatch.setattr(sfw, "_forecaster_key", None)
    return settings


async def test_jobs_skip_silently_without_artifact(worker_env):
    assert await sfw.generate_segment_forecasts({}) is None
    assert await sfw.refresh_segment_profile({}) is None
    assert await sfw.backup_segment_artifact({}) is None


def _copy_artifact(trained, root):
    import shutil

    shutil.copytree(trained.root / "t1", root / "t1")
    (root / "LATEST").write_text("t1")


async def test_backup_uploads_manifest_files_then_marks_verified(trained, worker_env, tmp_path, fake_redis):
    _copy_artifact(trained, tmp_path)
    calls = []

    async def fake_backup(files, remote_dir, archive_settings, staging_root=None):
        calls.append((sorted(p.name for p in files), remote_dir, staging_root))
        return []

    out = await sfw.backup_segment_artifact({}, "t1", backup=fake_backup)
    assert out["status"] == "yedeklendi" and out["remote_dir"] == "b2:bucket/models/segment/t1"
    names, remote_dir, staging = calls[0]
    assert "manifest.json" in names and "meta.json" in names and "model_h15.txt" in names
    assert "b2_backup.json" not in names and staging == tmp_path
    marker = json.loads((tmp_path / "t1" / sfw.BACKUP_MARKER).read_text())
    assert set(marker["files"]) == set(names) and all(len(f["sha1"]) == 40 for f in marker["files"].values())
    assert sfw.is_backed_up(tmp_path, "t1")
    assert (await sfw.backup_segment_artifact({}, "t1", backup=fake_backup))["status"] == "zaten yedekli"
    assert len(calls) == 1


async def test_backup_mismatch_or_bad_manifest_warns_without_marker(trained, worker_env, tmp_path, fake_redis):
    _copy_artifact(trained, tmp_path)

    async def mismatched(files, remote_dir, archive_settings, staging_root=None):
        return ["model_h60.txt"]

    out = await sfw.backup_segment_artifact({}, "t1", backup=mismatched)
    assert out["status"] == "hata" and "model_h60.txt" in out["detail"]
    assert not sfw.is_backed_up(tmp_path, "t1")
    assert any(k.endswith(sfw.BACKUP_ALERT_KEY) for k in fake_redis.data)

    (tmp_path / "t1" / "meta.json").write_text("{}")
    called = []

    async def never(*a, **k):
        called.append(1)
        return []

    out = await sfw.backup_segment_artifact({}, "t1", backup=never)
    assert out["status"] == "hata" and "manifest tutmuyor" in out["detail"] and not called


async def test_backup_enqueued_at_most_once_per_attempt_window(worker_env, tmp_path, fake_redis):
    class Queue:
        def __init__(self):
            self.jobs = []

        async def enqueue_job(self, name, *args, **kwargs):
            self.jobs.append((name, args))

    q = Queue()
    await sfw._maybe_enqueue_backup({"redis": q}, "t1")
    await sfw._maybe_enqueue_backup({"redis": q}, "t1")
    assert q.jobs == [(sfw.BACKUP_JOB, ("t1",))]
    key = sfw.ATTEMPT_KEY.format(version="t1")
    assert fake_redis.ttl[key] == int(sfw.BACKUP_ATTEMPT_TTL.total_seconds())


async def test_startup_job_is_deferred():
    class Queue:
        async def enqueue_job(self, name, *args, **kwargs):
            self.call = (name, kwargs)

    q = Queue()
    await sfw.enqueue_segment_forecast_startup({"redis": q})
    assert q.call == (sfw.STARTUP_JOB, {"_defer_by": sfw.STARTUP_DELAY})
    await sfw.enqueue_segment_forecast_startup({})


# ── monitor ─────────────────────────────────────────────────────────────────

def test_check_segment_model():
    missing = check_segment_model(True, None, "/data/models")
    assert missing.key == "segfc_model" and missing.level == Level.WARNING and "/data/models/LATEST" in missing.detail
    assert check_segment_model(True, "v1", "/data/models").level is None
    assert check_segment_model(False, None, "/data/models").level is None


def test_check_redis_memory():
    mb = 2**20
    high = check_redis_memory(400 * mb, 512 * mb, "volatile-lru")
    assert high.key == "redis_memory" and high.level == Level.WARNING and "%78" in high.detail
    assert check_redis_memory(358 * mb, 512 * mb, "volatile-lru").level is None
    assert check_redis_memory(400 * mb, 0, "noeviction").level is None
    assert check_redis_memory(None, 512 * mb, None).level is None


# ── API ─────────────────────────────────────────────────────────────────────

class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _Session:
    def __init__(self, rows, seen):
        self.rows, self.seen = rows, seen

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt, params=None):
        self.seen.append(params)
        return _Rows(self.rows)


@pytest.fixture
def api(fake_redis, monkeypatch):
    from src.api.v1.routes import segment_forecast

    async def redis_getter():
        return fake_redis

    state = SimpleNamespace(rows=[], seen=[])
    monkeypatch.setattr(segment_forecast, "get_redis", redis_getter)
    monkeypatch.setattr(segment_forecast, "AsyncSessionLocal", lambda: _Session(state.rows, state.seen))
    monkeypatch.setattr(segment_forecast, "get_settings",
                        lambda: SimpleNamespace(segment_forecast=SimpleNamespace(horizons=[15, 60])))
    app = FastAPI()
    app.include_router(segment_forecast.router, prefix="/api/v1")
    client = TestClient(app)
    client.state = state
    return client


META = {"version": "v1", "issued_at": "2026-12-21T10:00:00+00:00", "origin_bin_start": "2026-12-21T09:45:00+00:00",
        "horizons_min": [15, 30, 60], "served": {"15": "model", "30": "persistence", "60": "model"},
        "backtest": {"15": {"served": "model"}}}


def test_forecast_horizon_validation_and_missing(api, fake_redis):
    assert api.get("/api/v1/segments/forecast").status_code == 422
    assert api.get("/api/v1/segments/forecast?horizon=60").status_code == 404
    r = api.get("/api/v1/segments/forecast?horizon=30")
    assert r.status_code == 422 and "[15, 60]" in r.json()["detail"]
    fake_redis.data["segfc:meta"] = json.dumps(META)
    assert api.get("/api/v1/segments/forecast?horizon=30").status_code == 404
    assert api.get("/api/v1/segments/forecast?horizon=45").status_code == 422


def test_forecast_returns_raw_horizon_json(api, fake_redis):
    payload = '{"version":"v1","horizon_min":60,"served":"model","segments":[[7,41.5,2]]}'
    fake_redis.data["segfc:meta"] = json.dumps(META)
    fake_redis.data["segfc:h:60"] = payload
    r = api.get("/api/v1/segments/forecast?horizon=60")
    assert r.status_code == 200 and r.text == payload
    assert r.headers["content-type"].startswith("application/json")


def test_meta_endpoint(api, fake_redis):
    assert api.get("/api/v1/segments/forecast/meta").status_code == 404
    fake_redis.data["segfc:meta"] = json.dumps(META)
    assert api.get("/api/v1/segments/forecast/meta").json()["served"]["30"] == "persistence"


def test_single_segment_endpoint(api, fake_redis):
    fake_redis.data["segfc:meta"] = json.dumps(META)
    fake_redis.data["segfc:seg"] = {"7": json.dumps([[15, 41.5, 2], [30, 30.0, 3], [60, 22.0, 3]])}
    body = api.get("/api/v1/segments/forecast/segment/7").json()
    assert body["segment_id"] == 7 and body["version"] == "v1"
    assert body["forecasts"][0] == {"horizon_min": 15, "speed_kmh": 41.5, "congestion_class": 2,
                                    "target_start": "2026-12-21T10:00:00+00:00", "served": "model"}
    assert body["forecasts"][1]["served"] == "persistence"
    assert api.get("/api/v1/segments/forecast/segment/8").status_code == 404


def test_redis_down_is_503(api, fake_redis):
    fake_redis.fail = True
    assert api.get("/api/v1/segments/forecast/meta").status_code == 503
    assert api.get("/api/v1/segments/forecast/segment/7").status_code == 503


def test_metrics_endpoint_weighted_rows_and_backtest(api, fake_redis):
    fake_redis.data["segfc:meta"] = json.dumps(META)
    api.state.rows.append({
        "horizon_min": 60, "hours": 24, "n": 250_000, "mae_kmh": 3.5, "class_acc": 0.77123, "macro_f1": 0.6,
        "persistence_mae_kmh": 5.0, "jam_n": 30_000, "jam_mae_kmh": 7.25, "persistence_jam_mae_kmh": 9.0,
        "served": ["model"], "versions": ["v1"],
    })
    body = api.get("/api/v1/segments/forecast/metrics?hours=48").json()
    h = body["horizons"][0]
    assert h["horizon_min"] == 60 and h["n"] == 250_000 and h["skill_vs_persistence"] == pytest.approx(0.3)
    assert h["class_acc"] == 0.7712 and h["served"] == ["model"] and h["model_versions"] == ["v1"]
    assert body["backtest"] == META["backtest"] and body["version"] == "v1" and body["hours"] == 48
    assert body["jam_min_class"] == 4
    since = api.state.seen[0]["since"]
    assert timedelta(hours=47.9) < datetime.now(UTC) - since < timedelta(hours=48.1)
    assert api.get("/api/v1/segments/forecast/metrics?hours=0").status_code == 422
    assert api.get("/api/v1/segments/forecast/metrics?hours=5000").status_code == 422


# ── sınıf kümesi (Faz 6b): eşik sayısı → üretilebilen sınıflar ─────────────

def test_five_class_thresholds_produce_class_5():
    from src.segment_forecast.profile import classes_of, fit_class_thresholds, ratio_to_class

    rng = np.random.default_rng(1)
    S, T = 30, 4000
    true_thr = np.clip(np.array([0.7, 0.5, 0.3, 0.15]) + rng.normal(0, 0.02, (S, 1)), 0.05, 0.9)
    ratio = rng.uniform(0.02, 1.1, (S, T)).astype(np.float32)
    cc = (1 + (ratio[:, :, None] < true_thr[:, None, :]).sum(axis=2)).astype(np.int8)
    thr = fit_class_thresholds(ratio, cc, n_classes=5)
    assert thr.shape == (S, 4) and np.abs(thr - true_thr).max() < 0.02
    assert (np.diff(thr, axis=1) <= 0).all()
    cls = ratio_to_class(ratio[:, 0], thr)
    assert (cls == cc[:, 0]).mean() > 0.95 and set(np.unique(cc[:, :50])) >= {5}
    assert classes_of(thr) == (1, 2, 3, 4, 5)
    assert fit_class_thresholds(ratio, cc).shape == (S, 3)
    assert classes_of(fit_class_thresholds(ratio, cc)) == (1, 2, 3, 4)
    with pytest.raises(ValueError):
        fit_class_thresholds(ratio, cc, n_classes=6)
    assert ratio_to_class(np.array([np.nan, 0.1], np.float32), thr[:2]).tolist()[0] == 0


def test_macro_f1_over_given_classes():
    p, t = np.array([5, 5, 1]), np.array([5, 4, 1])
    assert macro_f1(p, t) == pytest.approx(0.5, abs=1e-4)                     # 1 ve 4; 5 ortalamada yok
    assert macro_f1(p, t, (1, 2, 3, 4, 5)) == pytest.approx((1 + 0 + 2 / 3) / 3, abs=1e-4)
    assert class_metrics(p, t, (1, 2, 3, 4, 5))["macro_f1"] == pytest.approx((1 + 2 / 3) / 3, abs=1e-4)


def test_metrics_row_uses_run_classes():
    j = pd.DataFrame({"speed": [50.0, 8.0, 7.0], "cls": [1, 5, 5],
                      "speed_kmh": [52.0, 9.0, 12.0], "congestion_class": [1, 5, 4]})
    assert sfw.metrics_row(j, pd.DataFrame())["mf1"] == pytest.approx(0.5, abs=1e-4)
    assert sfw.metrics_row(j, pd.DataFrame(), (1, 2, 3, 4, 5))["mf1"] == pytest.approx((1 + 0 + 2 / 3) / 3, abs=1e-4)


def test_artifact_classes_from_meta_or_threshold_columns(trained, tmp_path):
    import dataclasses

    from src.segment_forecast.inference import SegmentForecaster
    from src.segment_forecast.model import Artifact, threshold_columns

    assert json.loads((trained.root / "t1" / "meta.json").read_text())["classes"] == [1, 2, 3, 4, 5]
    art = Artifact.load(trained.root, "t1")
    assert SegmentForecaster(art).classes == (1, 2, 3, 4, 5)
    assert threshold_columns(pd.read_parquet(trained.root / "t1" / "segments.parquet").columns)[-1] == "thr4"

    thr3 = art.statics.thresholds[:, :3]
    old_meta = {k: v for k, v in art.meta.items() if k != "classes"}  # Faz 6a artefaktlarında alan yok
    art4 = dataclasses.replace(art, version="t4", meta=old_meta,
                               statics=dataclasses.replace(art.statics, thresholds=thr3))
    art4.save(tmp_path, make_latest=False)
    cols = pd.read_parquet(tmp_path / "t4" / "segments.parquet").columns
    assert threshold_columns(cols) == ["thr1", "thr2", "thr3"]
    loaded = Artifact.load(tmp_path, "t4")
    assert loaded.statics.thresholds.shape == thr3.shape
    assert SegmentForecaster(loaded).classes == (1, 2, 3, 4)
    assert threshold_columns(["thr10", "thr2", "x", "thr1"]) == ["thr1", "thr2", "thr10"]

