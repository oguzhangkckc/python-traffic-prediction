"""Faz 6c: aylık segment trainer'ı — bellek kapısı, karar kuralları, şampiyonla aynı örneklerde karşılaştırma,
terfi (LATEST + B2), durum kaydı ve monitor kontrolü (sentetik veri; DB / ağ gerektirmez)."""

from __future__ import annotations

import json
import shutil
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from src.infrastructure.notify.base import Level
from src.segment_forecast import trainer as tr
from src.segment_forecast.model import verify_manifest
from src.segment_forecast.store import BinStore
from src.services.monitor_checks import check_segment_trainer

BM = 15
UTC = timezone.utc
NOW = datetime(2026, 11, 14, 1, 30, tzinfo=UTC)
FAST = dict(val_days=3, max_train_rows=20_000, learning_rate=0.2, num_leaves=15, max_rounds=40, early_stopping=10,
            refit=False)


# ── saf yardımcılar ─────────────────────────────────────────────────────────

def test_proc_helpers(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:  8000000 kB\nMemAvailable:  3670016 kB\n")
    assert tr.mem_available_gib(str(meminfo)) == pytest.approx(3.5)
    assert tr.mem_available_gib(str(tmp_path / "yok")) is None
    adj = tmp_path / "oom_score_adj"
    assert tr.set_oom_score_adj(1000, str(adj)) and adj.read_text() == "1000"
    assert not tr.set_oom_score_adj(1000, str(tmp_path / "yok" / "x"))
    peak = tmp_path / "memory.peak"
    peak.write_text(str(3 * 2**30))
    assert tr.cgroup_peak_mb(str(peak)) == 3072.0
    assert tr.cgroup_peak_mb(str(tmp_path / "yok")) is None


def test_decide_rules():
    assert tr.decide(9.0, 10.0, 5.9, 6, 0.02)[0] == tr.DECISION_NONE
    assert tr.decide(9.8, 10.0, 7.0, 6, 0.02)[0] == tr.DECISION_PROMOTE
    assert tr.decide(9.81, 10.0, 7.0, 6, 0.02)[0] == tr.DECISION_KEEP
    assert tr.decide(None, 10.0, 7.0, 6, 0.02)[0] == tr.DECISION_NONE


def test_eval_window_starts_after_champion_training_data():
    cand = {"test_start": "2026-11-07T00:00:00+00:00", "data_end": "2026-11-14T00:00:00+00:00"}
    start, end, days = tr.eval_window(cand, {"data_end": "2026-10-29T00:00:00+00:00"})
    assert (start, days) == (pd.Timestamp("2026-11-07T00:00Z"), 7.0)
    start, _, days = tr.eval_window(cand, {"data_end": "2026-11-10T00:00:00+00:00"})
    assert (start, days) == (pd.Timestamp("2026-11-10T00:00Z"), 4.0)
    assert tr.eval_window(cand, {"data_end": "2026-11-20T00:00:00+00:00"})[2] == 0.0


def test_ok_this_month_and_reference():
    assert tr.ok_this_month({"last_ok_at": "2026-11-03T02:00:00+00:00"}, NOW)
    assert not tr.ok_this_month({"last_ok_at": "2026-10-31T23:00:00+00:00"}, NOW)
    assert not tr.ok_this_month({"status": "atlandı"}, NOW)
    artifact = {"created_at": "2026-09-01T00:00:00+00:00"}
    ref, src = tr.last_ok_reference({"last_ok_at": "2026-11-03T02:00:00+00:00"}, artifact)
    assert (ref.day, src) == (3, "trainer")
    ref, src = tr.last_ok_reference({"status": "atlandı"}, artifact)
    assert (ref.month, src) == (9, "artifact")
    assert tr.last_ok_reference(None, None) == (None, "")


def test_check_segment_trainer():
    stale = timedelta(days=35)
    ok = check_segment_trainer(True, NOW - timedelta(days=34), "trainer", NOW, stale)
    assert ok.level is None and ok.key == "segfc_trainer"
    warn = check_segment_trainer(True, NOW - timedelta(days=40), "trainer", NOW, stale, "atlandı", "MemAvailable 2 GiB")
    assert warn.level is Level.WARNING and "40 gün" in warn.detail and "MemAvailable" in warn.detail
    art = check_segment_trainer(True, NOW - timedelta(days=36), "artifact", NOW, stale)
    assert art.level is Level.WARNING and "hiç başarılı tur yok" in art.detail
    assert check_segment_trainer(False, NOW - timedelta(days=99), "trainer", NOW, stale).level is None
    assert check_segment_trainer(True, None, "", NOW, stale).level is None


async def test_state_falls_back_to_file_and_sets_ttl(tmp_path, fake_redis):
    await tr.save_state(fake_redis, tmp_path, {"status": "tamam", "last_ok_at": NOW.isoformat()})
    assert fake_redis.ttl[tr.REDIS_KEY] == int(tr.REDIS_TTL.total_seconds())
    await fake_redis.delete(tr.REDIS_KEY)
    assert (await tr.read_state(fake_redis, tmp_path))["last_ok_at"] == NOW.isoformat()
    assert (await tr.read_state(None, tmp_path))["status"] == "tamam"


# ── sentetik tur ────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from src.segment_forecast.ingest import ingest_local
    from src.segment_forecast.model import TrainConfig, train
    from src.segment_forecast.synthetic import generate_archive

    tmp = tmp_path_factory.mktemp("trainer")
    generate_archive(tmp / "arch", date(2026, 10, 5), 40, n_segments=30, snapshot_minutes=5, seed=5)
    store = BinStore(tmp / "bins")
    ingest_local(tmp / "arch", store, date(2026, 10, 5), date(2026, 11, 13), BM)
    geom = str(tmp / "arch" / "segment_geometry.json")
    cfg = TrainConfig(horizons_min=[15, 60], test_days=3, n_classes=4, profile_window_days=14, **FAST)
    champions = tmp / "champions"
    for version, end in (("c_old", "2026-10-29"), ("c_recent", "2026-11-10")):
        train(store, champions, cfg, geom, start=pd.Timestamp("2026-10-05T00:00Z"),
              end=pd.Timestamp(f"{end}T00:00Z"), version=version, make_latest=False)
    return SimpleNamespace(tmp=tmp, store=store, geom=geom, champions=champions)


def _settings(root, world, geometry_path):
    from config.settings import ArchiveSettings, NotifySettings, SegmentForecastSettings

    return SimpleNamespace(
        db=SimpleNamespace(host="db", port=5432, name="x", user="u", password=""),
        segment_forecast=SegmentForecastSettings(
            _env_file=None, artifacts_dir=str(root), bins_dir=str(world.store.root), geometry_path=str(geometry_path),
            profile_window_days=14, **{"SEGFC_HORIZONS": "15,60"},
        ),
        archive=ArchiveSettings(_env_file=None, enabled=True, b2_remote="b2:bucket"),
        notify=NotifySettings(_env_file=None),
    )


class _Alerts:
    def __init__(self):
        self.events = []

    async def notify_event(self, level, title, detail):
        self.events.append((level, title, detail))
        return True


@pytest.fixture
def env(tmp_path, world, fake_redis, monkeypatch):
    root = tmp_path / "models"
    root.mkdir()
    geometry_path = tmp_path / "geo" / "segment_geometry.json"
    settings = _settings(root, world, geometry_path)
    uploads = []

    def db_export(db, out):
        rows = json.loads(open(world.geom, encoding="utf-8").read())
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rows), encoding="utf-8")
        return len(rows)

    async def redis_getter():
        return fake_redis

    async def fake_backup(files, remote_dir, archive_settings, staging_root=None):
        uploads.append((remote_dir, sorted(p.name for p in files)))
        return []

    monkeypatch.setattr("config.settings.get_settings", lambda: settings)
    monkeypatch.setattr("src.infrastructure.cache.redis_manager.get_redis", redis_getter)
    monkeypatch.setattr(tr, "mem_available_gib", lambda: 6.0)

    def use_champion(version):
        shutil.copytree(world.champions / version, root / version)
        (root / "LATEST").write_text(version)

    def opts(**kw):
        base = tr.options_from_settings(settings.segment_forecast)
        base.days, base.threads, base.version, base.train_overrides = 40, 2, "v_new", dict(FAST)
        for k, v in kw.items():
            setattr(base, k, v)
        return base

    async def run(o, alerts=None, geometry_export=db_export):
        return await tr.run_trainer(settings, o, redis=fake_redis, alerts=alerts or _Alerts(), backup=fake_backup,
                                    now=NOW, geometry_export=geometry_export)

    return SimpleNamespace(root=root, settings=settings, uploads=uploads, use_champion=use_champion, opts=opts,
                           run=run, redis=fake_redis, geometry_path=geometry_path, world=world)


async def test_full_round_measures_champion_on_same_samples_then_promotes(env):
    env.use_champion("c_old")
    alerts = _Alerts()
    state = await env.run(env.opts(min_improvement=-1.0), alerts)  # karar yolunu zorla: her fark terfi

    ev = state["evaluation"]
    assert state["status"] == "tamam" and ev["decision"] == tr.DECISION_PROMOTE
    assert ev["champion"] == "c_old" and ev["eval_days"] == 7.0
    for h in ("15", "60"):
        row = ev["per_horizon"][h]
        assert row["n"] > 1000
        assert row["champion_mae"] > 0 and row["candidate_mae"] > 0
        assert set(row["champion_all"]) == {"model", "persistence", "profile"}
    assert (env.root / "LATEST").read_text() == "v_new" and state["active"] == "v_new"
    assert state["backup"] == "yedeklendi"
    remote, names = env.uploads[0]
    assert remote == "b2:bucket/models/segment/v_new" and tr.SAMPLES_FILE in names and "report.md" in names

    meta = json.loads((env.root / "v_new" / "meta.json").read_text())
    assert meta["config"]["n_classes"] == 5 and meta["classes"] == [1, 2, 3, 4, 5]
    assert verify_manifest(env.root / "v_new") == []
    report = (env.root / "v_new" / "report.md").read_text()
    assert "## Trainer kararı" in report and "**terfi**" in report and "c_old" in report
    geo = state["geometry"]
    assert geo["source"] == "db" and geo["file_segments"] == 40  # sentetik: 30 segment + bazılarının ters yönü
    assert geo["segments"] == meta["n_segments"] and geo["segments_with_geometry"] == meta["geometry_segments"] > 0
    assert f"{geo['segments_with_geometry']}/{geo['segments']} segmentin geometrisi var" in report
    assert state["pruned"] == []

    saved = json.loads(env.redis.data[tr.REDIS_KEY])
    assert saved["last_ok_at"] == NOW.isoformat() and saved["peak_rss_mb"] > 0 and saved["duration_s"] > 0
    assert env.redis.ttl[tr.REDIS_KEY] > 0
    assert json.loads((env.root / tr.STATE_FILE).read_text())["evaluation"]["decision"] == tr.DECISION_PROMOTE
    assert alerts.events[0][0] is Level.INFO and "terfi" in alerts.events[0][1]


async def test_round_keeps_champion_when_not_clearly_better(env):
    env.use_champion("c_old")
    state = await env.run(env.opts(min_improvement=0.99))
    assert state["evaluation"]["decision"] == tr.DECISION_KEEP
    assert (env.root / "LATEST").read_text() == "c_old" and state["active"] == "c_old"
    assert not env.uploads and "backup" not in state
    assert state["last_ok_at"] == NOW.isoformat()


async def test_no_decision_when_champion_has_under_six_days_after_training(env):
    env.use_champion("c_recent")
    state = await env.run(env.opts(min_improvement=-1.0))
    ev = state["evaluation"]
    assert ev["decision"] == tr.DECISION_NONE and ev["eval_days"] == 4.0 and not ev["per_horizon"]
    assert "4.0 gün" in ev["reason"]
    assert (env.root / "LATEST").read_text() == "c_recent" and not env.uploads
    assert (env.root / "v_new" / tr.SAMPLES_FILE).exists()
    assert "karar yok" in (env.root / "v_new" / "report.md").read_text()


async def test_first_artifact_is_promoted_without_champion(env):
    state = await env.run(env.opts(no_backup=True))
    assert state["evaluation"]["decision"] == tr.DECISION_PROMOTE and state["evaluation"]["champion"] is None
    assert (env.root / "LATEST").read_text() == "v_new" and state["backup"].startswith("atlandı")


async def test_low_memory_skips_with_warning_and_keeps_last_ok(env, monkeypatch):
    env.use_champion("c_old")
    await tr.save_state(env.redis, env.root, {"status": "tamam", "last_ok_at": "2026-10-02T03:00:00+00:00"})
    monkeypatch.setattr(tr, "mem_available_gib", lambda: 2.1)
    alerts = _Alerts()
    state = await env.run(env.opts(), alerts)
    assert state["status"] == "atlandı" and "2.10 GiB" in state["reason"]
    assert state["last_ok_at"] == "2026-10-02T03:00:00+00:00"
    assert not (env.root / "v_new").exists() and (env.root / "LATEST").read_text() == "c_old"
    assert alerts.events[0][0] is Level.WARNING


async def test_once_per_month_exits_without_touching_state(env):
    await tr.save_state(env.redis, env.root, {"status": "tamam", "last_ok_at": "2026-11-03T03:00:00+00:00"})
    before = env.redis.data[tr.REDIS_KEY]
    state = await env.run(env.opts(once_per_month=True))
    assert state["status"] == "gerek yok" and env.redis.data[tr.REDIS_KEY] == before
    assert not (env.root / "v_new").exists()


async def test_failure_reports_error_and_leaves_latest(env, monkeypatch):
    env.use_champion("c_old")

    def boom(*a, **k):
        raise MemoryError("panel")

    monkeypatch.setattr("src.segment_forecast.model.train", boom)
    alerts = _Alerts()
    state = await env.run(env.opts(), alerts)
    assert state["status"] == "hata" and "MemoryError" in state["reason"] and state["active"] == "c_old"
    assert state["last_ok_at"] is None and alerts.events[0][1] == "Segment trainer başarısız"


def test_evaluate_artifact_without_samples_has_no_decision(world, tmp_path):
    for v in ("c_old", "c_recent"):
        shutil.copytree(world.champions / v, tmp_path / v)
    meta_path = tmp_path / "c_recent" / "meta.json"
    meta = json.loads(meta_path.read_text())
    meta["test_start"] = "2026-11-07T00:00:00+00:00"
    meta["data_end"] = "2026-11-14T00:00:00+00:00"
    meta_path.write_text(json.dumps(meta))
    ev = tr.evaluate_artifact(tmp_path, "c_recent", "c_old", world.store, profile_window_days=14,
                              min_decision_days=6, min_improvement=0.02)
    assert ev.decision == tr.DECISION_NONE and tr.SAMPLES_FILE in ev.reason


async def test_interrupted_previous_round_is_reported(env):
    env.use_champion("c_recent")
    await tr.save_state(env.redis, env.root, {"status": tr.STATUS_RUNNING, "run_at": "2026-11-13T01:30:00+00:00",
                                              "last_ok_at": "2026-10-02T03:00:00+00:00"})
    alerts = _Alerts()
    state = await env.run(env.opts(), alerts)
    assert alerts.events[0][0] is Level.WARNING and "yarıda" in alerts.events[0][1]
    assert "2026-11-13T01:30" in alerts.events[0][2]
    assert state["status"] == "tamam" and alerts.events[-1][0] is Level.INFO


async def test_running_marker_is_written_before_training(env, monkeypatch):
    env.use_champion("c_old")
    seen = {}

    def spy(*a, **k):
        seen["state"] = json.loads(env.redis.data[tr.REDIS_KEY])
        raise MemoryError("dur")

    monkeypatch.setattr("src.segment_forecast.model.train", spy)
    await tr.save_state(env.redis, env.root, {"status": "tamam", "last_ok_at": "2026-10-02T03:00:00+00:00"})
    await env.run(env.opts())
    assert seen["state"]["status"] == tr.STATUS_RUNNING
    assert seen["state"]["last_ok_at"] == "2026-10-02T03:00:00+00:00"


# ── geometri (her tur DB'den; olmazsa var olan dosya; o da yoksa eğitim yok) ─────

def _db_down(db, out):
    raise ConnectionError("could not connect to server")


def _train_spy(monkeypatch, seen):
    def spy(store, root, cfg, geometry, *a, **k):
        seen["geometry"] = geometry
        raise MemoryError("dur")

    monkeypatch.setattr("src.segment_forecast.model.train", spy)


async def test_geometry_is_exported_from_db_and_replaces_old_file(env, monkeypatch):
    env.geometry_path.parent.mkdir(parents=True)
    env.geometry_path.write_text(json.dumps([{"segment_id": 1, "coordinates": [[41.0, 29.0], [41.1, 29.1]]}]))
    seen = {}
    _train_spy(monkeypatch, seen)
    state = await env.run(env.opts())
    assert seen["geometry"] == str(env.geometry_path)
    assert len(json.loads(env.geometry_path.read_text())) == 40
    assert state["geometry"]["source"] == "db" and state["geometry"]["file_segments"] == 40
    assert not env.geometry_path.with_name(env.geometry_path.name + ".tmp").exists()


async def test_geometry_export_failure_continues_with_existing_file_and_warns(env, monkeypatch):
    env.geometry_path.parent.mkdir(parents=True)
    shutil.copy(env.world.geom, env.geometry_path)
    seen, alerts = {}, _Alerts()
    _train_spy(monkeypatch, seen)
    state = await env.run(env.opts(), alerts, geometry_export=_db_down)
    assert seen["geometry"] == str(env.geometry_path)
    geo = state["geometry"]
    assert geo["source"] == "dosya" and geo["file_segments"] == 40 and "ConnectionError" in geo["error"]
    warn = [e for e in alerts.events if e[1] == "Segment geometrisi DB'den alınamadı"]
    assert warn and warn[0][0] is Level.WARNING and str(env.geometry_path) in warn[0][2]


async def test_no_geometry_anywhere_skips_training(env, monkeypatch):
    env.use_champion("c_old")
    seen, alerts = {}, _Alerts()
    _train_spy(monkeypatch, seen)
    await tr.save_state(env.redis, env.root, {"status": "tamam", "last_ok_at": "2026-10-02T03:00:00+00:00"})
    state = await env.run(env.opts(), alerts, geometry_export=_db_down)
    assert "geometry" not in seen and not (env.root / "v_new").exists()
    assert state["status"] == "atlandı" and state["reason"].startswith("geometri yok")
    assert "--allow-no-geometry" in state["reason"] and state["last_ok_at"] == "2026-10-02T03:00:00+00:00"
    assert (env.root / "LATEST").read_text() == "c_old"
    assert alerts.events[-1][:2] == (Level.WARNING, "Segment trainer atlandı — geometri yok")


async def test_allow_no_geometry_trains_without_graph(env, monkeypatch):
    seen = {}
    _train_spy(monkeypatch, seen)
    state = await env.run(env.opts(allow_no_geometry=True), geometry_export=_db_down)
    assert "geometry" in seen and seen["geometry"] is None and state["geometry"]["source"] == "yok"


def test_geometry_file_with_empty_db_result_is_not_overwritten(tmp_path):
    path = tmp_path / "segment_geometry.json"
    path.write_text(json.dumps([{"segment_id": 7, "coordinates": [[41.0, 29.0], [41.1, 29.1]]}]))

    def empty(db, out):
        raise ValueError("segment_geometry tablosu boş")

    geo = tr.prepare_geometry(None, path, empty)
    assert geo["source"] == "dosya" and geo["file_segments"] == 1 and "boş" in geo["error"]
    assert tr.prepare_geometry(None, tmp_path / "yok.json", empty)["source"] == "yok"


# ── sürüm temizliği ─────────────────────────────────────────────────────────

def _fake_version(root, name, created):
    d = root / name
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"created_at": created}))


def test_prune_keeps_recent_active_and_champion(tmp_path):
    for i in range(1, 7):
        _fake_version(tmp_path, f"v{i}", f"2026-0{i}-01T00:00:00+00:00")
    (tmp_path / "yarim").mkdir()  # meta.json yok: sürüm sayılmaz, dokunulmaz
    removed = tr.prune_versions(tmp_path, keep={"v1", "v2", None}, recent=3)
    assert removed == ["v3"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["v1", "v2", "v4", "v5", "v6", "yarim"]
    assert tr.prune_versions(tmp_path, keep={"v1", "v2"}, recent=3) == []


async def test_round_prunes_old_versions_but_not_active(env, monkeypatch):
    env.use_champion("c_old")
    for i in range(1, 5):
        _fake_version(env.root, f"old{i}", f"2026-01-0{i}T00:00:00+00:00")
    _train_spy(monkeypatch, {})
    state = await env.run(env.opts())
    assert state["status"] == "hata" and sorted(state["pruned"]) == ["old1", "old2"]
    assert (env.root / "c_old").exists() and (env.root / "LATEST").read_text() == "c_old"
