"""Faz 5: şampiyon/challenger kararı (sahte modeller), sürüm deposu, restart'sız yükleme, rollback, bildirim."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.data.repositories.model_registry_repository import RegistryVersion
from src.scripts.rollback_model import choose_target
from src.services import forecast_metrics as fm
from src.services import model_loader
from src.services import model_store as ms
from src.services import retrain as rt
from src.services import training_data as td

UTC = timezone.utc


def _angle_index(sin: np.ndarray, cos: np.ndarray, period: int) -> np.ndarray:
    return np.rint(np.mod(np.arctan2(sin, cos), 2 * np.pi) * period / (2 * np.pi)).astype(int) % period


def _key(X: pd.DataFrame) -> list[tuple[int, int, int]]:
    """Takvim özelliklerinden (ay, gün, saat) — 60 günlük test aralığında saati tekil belirler."""
    m = _angle_index(X["month_sin"].to_numpy(), X["month_cos"].to_numpy(), 12)
    d = _angle_index(X["day_sin"].to_numpy(), X["day_cos"].to_numpy(), 31)
    h = _angle_index(X["hour_sin"].to_numpy(), X["hour_cos"].to_numpy(), 24)
    return list(zip(m, d, h, strict=True))


class Oracle:
    """Gerçek seriyi bilen model (+ sabit sapma); train yalnız örnek sayısını kaydeder."""

    name = "lightgbm"
    version = "fake"

    def __init__(self, truth: pd.Series, bias: float = 0.0) -> None:
        local = truth.index.tz_convert("Europe/Istanbul")
        self.table = {(t.month % 12, t.day % 31, t.hour): v for t, v in zip(local, truth.to_numpy(), strict=True)}
        self.bias = bias
        self.trained: list[int] = []

    def train(self, X, y, holdout=0.2):
        assert holdout == 0
        assert not X.isna().any().any() and not y.isna().any()
        self.trained.append(len(X))

    def predict(self, X):
        return [self.table.get(k, 60.0) + self.bias for k in _key(X)]


class Constant(Oracle):
    def predict(self, X):
        return [30.0] * len(X)


def _truth(start: str = "2026-11-01", days: int = 45, seed: int = 0) -> pd.Series:
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=days * 24, freq="h", tz="UTC")
    hour = idx.tz_convert("Europe/Istanbul").hour
    day_level = np.repeat(rng.normal(0, 8, days), 24)
    return pd.Series(65 + 15 * np.sin(2 * np.pi * (hour - 9) / 24) + day_level + rng.normal(0, 2, len(idx)),
                     index=idx)


CFG = SimpleNamespace(backtest_days=14, recent_days=90, min_samples=168, min_improvement=0.02)


def _no_weather(grid):
    return pd.DataFrame({"RAIN_MM": 0.0, "SNOWFALL_CM": 0.0}, index=grid), 0


def _evaluate(truth, champion_bias=None, challenger=Oracle, swap=False, speed=None):
    speed = truth if speed is None else speed
    fe = td.fit_state(speed)
    champion = None if champion_bias is None else (Oracle(truth, champion_bias), fe)
    made = []

    def make():
        made.append(challenger(truth))
        return made[-1]

    end = speed.index.max() + pd.Timedelta(hours=1)
    ev, final = rt.evaluate_location(speed, _no_weather, champion, CFG, end, make, swap)
    return ev, final, made


def test_challenger_promoted_when_clearly_better_than_champion_and_profile():
    truth = _truth()
    ev, final, made = _evaluate(truth, champion_bias=6.0)
    assert ev.promote, ev.reason
    assert ev.chosen == "a" and set(ev.variants) == {"a"}          # geçmiş backtest'ten 90 günden kısa
    assert ev.variants["a"]["scores"]["mae1"] < 0.01
    assert ev.champion["mae1"] == pytest.approx(6.0) and ev.champion["mae24"] == pytest.approx(6.0)
    assert ev.profile["mae24"] > 3
    assert final is not None and final[0] is made[-1]
    # son eğitim backtest penceresini de içerir
    assert ev.final_samples == made[-1].trained[0] > made[0].trained[0]
    assert ev.origins > 300 and ev.history_days == 45


def test_champion_kept_when_challenger_not_two_percent_better():
    truth = _truth()
    ev, final, _ = _evaluate(truth, champion_bias=0.0)
    assert not ev.promote and "yeterince iyi değil" in ev.reason
    assert final is None


def test_challenger_worse_than_profile_never_promoted():
    truth = _truth()
    ev, final, _ = _evaluate(truth, champion_bias=40.0, challenger=Constant)
    assert not ev.promote and "profilden iyi değil" in ev.reason and final is None


def test_swap_suspect_blocks_promotion():
    ev, final, _ = _evaluate(_truth(), champion_bias=6.0, swap=True)
    assert not ev.promote and "takas" in ev.reason and final is None


def test_variant_b_needs_extra_samples():
    truth = _truth("2026-08-01", 140, seed=2)
    recent = truth[truth.index >= "2026-11-01"]
    # Ağustos'tan yalnız kurtarılmış 3 saatlik günler: (b) ek örnek getirmez
    sparse = truth[(truth.index < "2026-09-01") & (truth.index.hour < 3)]
    ev, _, _ = _evaluate(truth, champion_bias=6.0, speed=pd.concat([sparse, recent]))
    assert ev.variants["b"]["skipped"] == "(a)'ya göre ek örnek yok"
    # Ağustos tam: (b) ayrı eğitilir ve karşılaştırılır
    ev, _, made = _evaluate(truth, champion_bias=6.0)
    assert "scores" in ev.variants["b"] and ev.variants["b"]["samples"] > ev.variants["a"]["samples"]
    assert ev.variants["b"]["days"] > ev.variants["a"]["days"]


# ── Sürüm deposu, restart'sız yükleme, rollback ──────────────────────────────

class _Model:
    name = "lightgbm"

    def __init__(self, tag: str = "") -> None:
        self.tag = tag

    def save(self, path):
        Path(path).write_text(self.tag)


class _FE:
    def save_state(self, path):
        Path(path).write_text("fe")


def test_save_version_files_and_bundled_never_removed(tmp_path):
    files = ms.save_version(_Model("v1"), _FE(), tmp_path, "KUMKAPI", "2026.12.20.0200")
    assert [f.name for f in files] == [
        "lightgbm_KUMKAPI_2026.12.20.0200.lgbm.joblib", "lightgbm_KUMKAPI_2026.12.20.0200_features.joblib",
        "lightgbm_KUMKAPI_2026.12.20.0200.lgbm.joblib.sha256", "lightgbm_KUMKAPI_2026.12.20.0200_features.joblib.sha256",
    ]
    assert ms.versions_in(tmp_path, "lightgbm", "KUMKAPI") == {"2026.12.20.0200": files[0]}
    assert ms.versions_in(tmp_path, "lightgbm", "KUMKAP") == {}
    assert ms.remove_version_files(tmp_path, "lightgbm", "KUMKAPI", "2026.12.20.0200") == 4
    assert ms.remove_version_files(ms.BUNDLED_DIR, "lightgbm", "KUMKAPI", "1.0.0") == 0
    assert (ms.BUNDLED_DIR / "lightgbm" / "lightgbm_KUMKAPI_1.0.0.lgbm.joblib").is_file()
    assert ms.backup_remote_dir("b2:traffic-archive/", "KUMKAPI", "v") == "b2:traffic-archive/models/KUMKAPI/v"


def test_version_parsing_does_not_mix_codes():
    assert ms.version_of("lightgbm_KUMKAPI_1.0.0.lgbm.joblib", "lightgbm", "KUMKAPI") == "1.0.0"
    assert ms.version_of("lightgbm_KUMKAPI_DONUS_1.0.0.lgbm.joblib", "lightgbm", "KUMKAPI") is None
    assert ms.version_of("lightgbm_KUMKAPI_1.0.0_features.joblib", "lightgbm", "KUMKAPI") is None
    assert ms.version_key("2026.12.20.0200") > ms.version_key("1.0.0")


@pytest.fixture
def loader_env(tmp_path, monkeypatch):
    loaded = []

    class FakeLGB:
        name = "lightgbm"

        def __init__(self, version="1.0.0"):
            self.version = version

        def load(self, path):
            loaded.append(Path(path).name)

    monkeypatch.setattr(model_loader.ModelFactory, "create", lambda name, version="1.0.0": FakeLGB(version))
    monkeypatch.setattr(model_loader.TrafficFeatureEngineer, "load_state", lambda self, path: None)
    settings = SimpleNamespace(prediction=SimpleNamespace(default_model="lightgbm"),
                               app=SimpleNamespace(models_dir=str(tmp_path)))
    monkeypatch.setattr(model_loader, "get_settings", lambda: settings)
    model_loader.clear_cache()
    yield tmp_path, loaded
    model_loader.clear_cache()


def test_loader_falls_back_to_bundled_and_switches_version_without_restart(loader_env):
    models_dir, loaded = loader_env
    model, _ = model_loader.load_model_for_location("KUMKAPI", None)
    assert model.version == "1.0.0" and loaded == ["lightgbm_KUMKAPI_1.0.0.lgbm.joblib"]   # boş volume → imaj
    model_loader.load_model_for_location("KUMKAPI", None)
    assert len(loaded) == 1                                                                 # cache

    ms.save_version(_Model(), _FE(), models_dir, "KUMKAPI", "2026.12.20.0200")
    new = ms.ActiveModel("2026.12.20.0200", ms.SOURCE_TKM)
    model, _ = model_loader.load_model_for_location("KUMKAPI", new)
    assert model.version == "2026.12.20.0200" and loaded[-1] == "lightgbm_KUMKAPI_2026.12.20.0200.lgbm.joblib"

    model, _ = model_loader.load_model_for_location("KUMKAPI", ms.ActiveModel("1.0.0", ms.SOURCE_DETECTOR))
    assert model.version == "1.0.0" and len(loaded) == 3                                   # rollback
    # registry'deki sürümün dosyası yoksa en yeni dosyaya düşer
    model, _ = model_loader.load_model_for_location("KUMKAPI", ms.ActiveModel("2027.01.01.0000"))
    assert model.version == "2026.12.20.0200"


def _v(version, active=False, source=ms.SOURCE_TKM, days_ago=0):
    return RegistryVersion(version, active, datetime(2026, 12, 20, tzinfo=UTC) - timedelta(days=days_ago),
                           None, {"source": source})


def test_rollback_target_selection():
    versions = [_v("2026.12.20.0200", True), _v("2026.12.13.0200", days_ago=7),
                _v("1.0.0", source=ms.SOURCE_DETECTOR, days_ago=8)]
    available = {"2026.12.20.0200", "1.0.0"}
    assert choose_target(versions, available, None) == "1.0.0"       # aradaki sürümün dosyası yok
    assert choose_target(versions, available | {"2026.12.13.0200"}, None) == "2026.12.13.0200"
    with pytest.raises(ValueError, match="zaten aktif"):
        choose_target(versions, available, "2026.12.20.0200")
    with pytest.raises(ValueError, match="dosyası"):
        choose_target(versions, available, "2026.12.13.0200")
    with pytest.raises(ValueError, match="eski"):
        choose_target([_v("1.0.0", True, ms.SOURCE_DETECTOR)], {"1.0.0"}, None)


class FakeRepo:
    def __init__(self, versions: dict[int, list[RegistryVersion]] | None = None) -> None:
        self.rows = versions or {}
        self.calls: list[tuple] = []

    async def versions(self, loc_id):
        return list(self.rows.get(loc_id, []))

    async def active(self, loc_id):
        return next((ms.ActiveModel(v.version, v.source) for v in self.rows.get(loc_id, []) if v.is_active), None)

    async def register(self, loc_id, code, version, metrics, trained_at=None):
        self.calls.append(("register", code, version, metrics["source"]))
        self.rows.setdefault(loc_id, []).append(RegistryVersion(version, False, trained_at, None, metrics))

    async def activate(self, loc_id, version):
        self.calls.append(("activate", loc_id, version))
        self.rows[loc_id] = [RegistryVersion(v.version, v.version == version, v.trained_at, None, v.metrics)
                             for v in self.rows[loc_id]]
        return True

    async def delete(self, loc_id, version):
        self.calls.append(("delete", loc_id, version))

    async def mark_backup_verified(self, loc_id, version, at):
        self.calls.append(("verified", loc_id, version))


async def test_detector_champions_registered_once_and_activated():
    locs = [rt.LocationRow(1, "KUMKAPI", 41.0, 28.9), rt.LocationRow(2, "NOPE", 41.0, 28.9),
            rt.LocationRow(3, "FSM_AVRUPA", 41.0, 29.0)]
    repo = FakeRepo({3: [_v("2026.12.13.0200", True)]})
    assert await rt.register_detector_champions(repo, locs, "lightgbm") == ["KUMKAPI"]
    assert repo.calls == [("register", "KUMKAPI", "1.0.0", "detector-2025"), ("activate", 1, "1.0.0")]
    assert await rt.register_detector_champions(repo, locs, "lightgbm") == []


async def test_prune_keeps_newest_active_and_detector(tmp_path):
    loc = rt.LocationRow(1, "KUMKAPI", 41.0, 28.9)
    versions = [_v("v5"), _v("v4", days_ago=7), _v("v3", days_ago=14), _v("v2", True, days_ago=21),
                _v("v1", days_ago=28), _v("1.0.0", source=ms.SOURCE_DETECTOR, days_ago=35)]
    for v in ("v5", "v1"):
        ms.save_version(_Model(), _FE(), tmp_path, "KUMKAPI", v)
    repo = FakeRepo({1: versions})
    removed = await rt.prune_versions(repo, loc, tmp_path, "lightgbm", keep=3)
    assert removed == ["KUMKAPI@v1"]                  # v2 aktif (rollback edilmiş), 1.0.0 dedektör
    assert ("delete", 1, "v1") in repo.calls and ("delete", 1, "v2") not in repo.calls
    assert ms.version_files(tmp_path, "lightgbm", "KUMKAPI", "v1") == []
    assert len(ms.version_files(tmp_path, "lightgbm", "KUMKAPI", "v5")) == 4


async def test_backup_one_marks_verified_only_on_match(tmp_path):
    ms.save_version(_Model(), _FE(), tmp_path, "KUMKAPI", "v1")
    archive = SimpleNamespace(b2_remote="b2:traffic-archive")
    repo = FakeRepo()
    sent = []

    async def ok(files, remote_dir, settings):
        sent.append((remote_dir, sorted(f.name for f in files)))
        return []

    async def mismatch(files, remote_dir, settings):
        return ["lightgbm_KUMKAPI_v1.lgbm.joblib"]

    async def boom(files, remote_dir, settings):
        raise RuntimeError("quota")

    now = datetime(2026, 12, 20, 2, 30, tzinfo=UTC)
    assert await rt.backup_one(repo, 1, "KUMKAPI", "v1", tmp_path, "lightgbm", archive, ok, now) == "doğrulandı"
    assert sent[0][0] == "b2:traffic-archive/models/KUMKAPI/v1" and len(sent[0][1]) == 4
    assert repo.calls == [("verified", 1, "v1")]
    assert (await rt.backup_one(repo, 1, "KUMKAPI", "v1", tmp_path, "lightgbm", archive, mismatch, now)
            ).startswith("doğrulanamadı")
    assert (await rt.backup_one(repo, 1, "KUMKAPI", "v1", tmp_path, "lightgbm", archive, boom, now)
            ).startswith("başarısız: RuntimeError")
    assert await rt.backup_one(repo, 1, "KUMKAPI", "v9", tmp_path, "lightgbm", archive, ok, now) == "dosya yok"
    assert repo.calls == [("verified", 1, "v1")]


class FakeAlerts:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def notify_info(self, title, detail):
        self.calls.append(("info", title))

    async def notify_event(self, level, title, detail):
        self.calls.append(("event", level.value, title))

    async def fire(self, key, level, title, detail):
        self.calls.append(("fire", key, level.value))

    async def resolve(self, key):
        self.calls.append(("resolve", key))


class StreakRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def set(self, key, value, ex=None):
        self.data[key] = str(value)

    async def incr(self, key):
        self.data[key] = str(int(self.data.get(key, 0)) + 1)
        return int(self.data[key])


def _report(statuses, error=None, backup=None):
    report = rt.RetrainReport(started_at="2026-12-20T02:00:00+00:00", dry_run=False, error=error)
    for i, s in enumerate(statuses):
        report.results.append(rt.LocationResult(f"L{i}", s, "x", new_version="v" if s == rt.PROMOTED else None,
                                                backup=backup if s == rt.PROMOTED else None))
    return report


async def test_notify_report_streak_and_levels():
    redis, alerts = StreakRedis(), FakeAlerts()
    await rt.notify_report(_report([rt.PROMOTED, rt.KEPT, rt.SKIPPED], backup="doğrulandı"), alerts, redis)
    assert alerts.calls == [("info", "Haftalık model yeniden eğitimi"), ("resolve", rt.FAIL_ALERT_KEY)]
    assert json.loads(redis.data[rt.LAST_REPORT_KEY])["failed"] is False

    alerts.calls.clear()
    await rt.notify_report(_report([rt.KEPT, rt.ERROR], backup=None), alerts, redis)
    assert ("event", "warning", "Model yeniden eğitiminde lokasyon hatası") in alerts.calls
    assert redis.data[rt.FAIL_STREAK_KEY] == "0"

    alerts.calls.clear()
    await rt.notify_report(_report([rt.ERROR, rt.SKIPPED]), alerts, redis)
    assert ("event", "warning", "Model yeniden eğitimi başarısız") in alerts.calls
    alerts.calls.clear()
    await rt.notify_report(_report([], error="RuntimeError: db down"), alerts, redis)
    assert ("fire", rt.FAIL_ALERT_KEY, "critical") in alerts.calls
    assert redis.data[rt.FAIL_STREAK_KEY] == "2"

    alerts.calls.clear()
    await rt.notify_report(_report([rt.PROMOTED], backup="başarısız: RuntimeError: quota"), alerts, redis)
    assert ("resolve", rt.FAIL_ALERT_KEY) in alerts.calls
    assert ("event", "warning", "Model yedeği B2'ye yüklenemedi (sonraki turda yeniden denenir)") in alerts.calls
    assert redis.data[rt.FAIL_STREAK_KEY] == "0"


def test_report_failed_only_when_all_tried_locations_error():
    assert not _report([rt.SKIPPED, rt.SKIPPED]).failed
    assert not _report([rt.ERROR, rt.KEPT]).failed
    assert _report([rt.ERROR, rt.SKIPPED]).failed
    assert _report([], error="x").failed
    line = rt.LocationResult("KUMKAPI", rt.SKIPPED, "geçmiş 20/28 gün").line()
    assert line == "KUMKAPI: atlandı — geçmiş 20/28 gün"


def test_forecast_degradation_rule():
    stats = [
        fm.Degradation("A", 1, 6.5, 5.0, 120, 600),     # ×1.30 → kötüleşti
        fm.Degradation("A", 24, 8.0, 7.9, 120, 600),
        fm.Degradation("B", 1, 6.0, 5.0, 120, 600),     # ×1.20 → değil
        fm.Degradation("C", 1, 20.0, 5.0, 50, 600),     # son 7 gün az veri → karar yok
        fm.Degradation("D", 1, 20.0, 5.0, 120, 100),    # önceki 4 hafta az veri
    ]
    bad, judged = fm.degraded_locations(stats)
    assert set(bad) == {"A"} and [d.horizon for d in bad["A"]] == [1]
    assert judged == {"A", "B"}
    assert "×1.30" in bad["A"][0].describe()


def test_metric_day_is_local_yesterday():
    assert fm.yesterday(datetime(2026, 12, 20, 21, 30, tzinfo=UTC)).isoformat() == "2026-12-20"   # yerel 00:30
    assert fm.yesterday(datetime(2026, 12, 20, 5, 15, tzinfo=UTC)).isoformat() == "2026-12-19"
    assert fm.local_midnight(fm.yesterday(datetime(2026, 12, 20, 5, tzinfo=UTC))).astimezone(UTC).hour == 21
