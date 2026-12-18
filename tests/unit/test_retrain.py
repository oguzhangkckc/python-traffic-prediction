"""Faz 5/5b: şampiyon/challenger/profil kararı (sahte modeller), sızıntısız değerlendirme, tam gün kuralı,
sürüm deposu (profil türü dahil), restart'sız yükleme, rollback, bildirim."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from config.settings import RetrainSettings
from src.data.repositories.model_registry_repository import RegistryVersion
from src.models.profile_model import ProfileTrafficModel
from src.scripts.rollback_model import choose_target
from src.services import backtest as bt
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


CFG = SimpleNamespace(backtest_days=14, recent_days=90, min_samples=168, min_improvement=0.02,
                      min_decision_days=RetrainSettings.model_fields["min_decision_days"].default)


def _no_weather(grid):
    return pd.DataFrame({"RAIN_MM": 0.0, "SNOWFALL_CM": 0.0}, index=grid), 0


class Ridge:
    """Eğitim verisinden öğrenen deterministik model (en küçük kareler): tam gün kuralı testinde girdiye duyarlı."""

    name = "lightgbm"
    version = "fake"

    def train(self, X, y, holdout=0.2):
        A = np.c_[X.to_numpy(float), np.ones(len(X))]
        self.w = np.linalg.solve(A.T @ A + 1e-3 * np.eye(A.shape[1]), A.T @ y.to_numpy(float))

    def predict(self, X):
        return list(np.c_[X.to_numpy(float), np.ones(len(X))] @ self.w)


def _evaluate(truth, champion_bias=None, challenger=Oracle, swap=False, speed=None, train_to=None,
              profile=None):
    speed = truth if speed is None else speed
    fe = td.fit_state(speed)
    champion = None if champion_bias is None else rt.Champion(Oracle(truth, champion_bias), fe, train_to)
    made = []

    def make():
        made.append(challenger(truth))
        return made[-1]

    end = speed.index.max() + pd.Timedelta(hours=1)
    kwargs = {} if profile is None else {"make_profile": profile}
    ev, final = rt.evaluate_location(speed, _no_weather, champion, CFG, end, make, swap, **kwargs)
    return ev, final, made


def test_challenger_promoted_when_clearly_better_than_champion_and_profile():
    truth = _truth()
    ev, final, made = _evaluate(truth, champion_bias=6.0)
    assert ev.promote and ev.winner == bt.CHALLENGER, ev.reason
    assert ev.chosen == "a" and set(ev.variants) == {"a"}          # geçmiş backtest'ten 90 günden kısa
    assert ev.variants["a"]["scores"]["mae1"] < 0.01
    assert ev.champion["mae1"] == pytest.approx(6.0) and ev.champion["mae24"] == pytest.approx(6.0)
    assert ev.profile["mae24"] > 3
    assert final is not None and final.model is made[-1] and final.kind is None
    # son eğitim backtest penceresini de içerir
    assert ev.final_samples == final.samples == made[-1].trained[0] > made[0].trained[0]
    assert ev.origins > 300 and ev.history_days == 45
    # TKM görmemiş şampiyon (detector-2025): karar tüm pencerede
    assert ev.leak_free and ev.decision_origins == ev.origins and ev.full["champion"] == ev.champion


def test_champion_kept_when_challenger_not_two_percent_better():
    truth = _truth()
    ev, final, _ = _evaluate(truth, champion_bias=1.01, challenger=lambda t: Oracle(t, 1.0))
    assert not ev.promote and "challenger" in ev.reason and "şampiyondan yeterince iyi değil" in ev.reason
    assert final is None


def test_profile_chosen_over_close_challenger_and_replaces_bad_champion():
    truth = _truth()
    ev, final, _ = _evaluate(truth, champion_bias=2.0, challenger=lambda t: Oracle(t, 1.0),
                             profile=lambda: Oracle(truth, 1.01))
    assert ev.promote and ev.winner == bt.PROFILE, ev.reason
    assert "profilden yalnız %1.0 iyi" in ev.reason and ev.profile["mae1"] == pytest.approx(1.01)
    assert final is not None and final.kind == ms.KIND_PROFILE


def test_profile_promoted_when_best_by_margin():
    truth = _truth()
    ev, final, _ = _evaluate(truth, champion_bias=40.0, challenger=Constant)
    assert ev.promote and ev.winner == bt.PROFILE, ev.reason
    assert final.kind == ms.KIND_PROFILE and isinstance(final.model, ProfileTrafficModel)
    assert final.model.info["train_to"] == ev.end and final.model.info["train_from"] == truth.index.min().isoformat()
    # tüm tam günlerin ölçülen saatleri (backtest dahil); son yerel gün 3 saat (00–02), tam gün değil
    assert final.samples == ev.final_samples == td.full_days_only(truth).notna().sum() == len(truth) - 3
    assert "profil" in rt.LocationResult("X", rt.WOULD_PROMOTE, ev.reason, evaluation=asdict(ev)).line()


def test_swap_suspect_blocks_promotion():
    ev, final, _ = _evaluate(_truth(), champion_bias=6.0, swap=True)
    assert not ev.promote and "takas" in ev.reason and final is None
    ev, final, _ = _evaluate(_truth(), champion_bias=40.0, challenger=Constant, swap=True)
    assert not ev.promote and final is None                          # profil de terfi etmez


def test_champion_scored_only_after_its_train_to():
    truth = _truth()
    end = truth.index.max() + pd.Timedelta(hours=1)
    train_to = end - pd.Timedelta(days=9)                            # 14 günlük pencerenin ortası
    # eğitimde gördüğü saatlerde kusursuz, sonrasında 6 km/s sapma: tüm pencere iyimser olurdu
    leaky = truth + np.where(truth.index >= train_to, 6.0, 0.0)
    champion = rt.Champion(Oracle(leaky), td.fit_state(truth), train_to)
    ev, final = rt.evaluate_location(truth, _no_weather, champion, CFG, end, lambda: Oracle(truth, 1.0))
    assert ev.eval_from == train_to.isoformat() and ev.decision_days == pytest.approx(9.0) and ev.leak_free
    assert ev.decision_origins < ev.origins
    assert ev.champion["mae1"] == pytest.approx(6.0) and ev.champion["mae24"] == pytest.approx(6.0)
    assert ev.full["champion"]["mae1"] < 4.0                         # tam pencere raporda
    # challenger ve profil aynı başlangıç saatlerinde
    assert ev.variants["a"]["scores"]["n1"] == ev.champion["n1"] == ev.profile["n1"]
    assert ev.variants["a"]["scores"]["n1"] < ev.full["a"]["n1"]
    assert ev.promote and ev.winner == bt.CHALLENGER and final is not None
    line = rt.LocationResult("FSM_AVRUPA", rt.PROMOTED, ev.reason, evaluation=asdict(ev)).line()
    assert "karar 9.0 gün" in line and "tam pencere:" in line


def test_min_decision_days_defaults_to_six():
    assert CFG.min_decision_days == 6.0


@pytest.mark.parametrize("days,decides", [(6.0, True), (5.9, False), (5.0, False)])
def test_decision_needs_min_decision_days_of_leak_free_window(days, decides):
    truth = _truth()
    end = truth.index.max() + pd.Timedelta(hours=1)
    ev, final, _ = _evaluate(truth, champion_bias=6.0, train_to=end - pd.Timedelta(days=days))
    assert ev.decision_days == pytest.approx(days) and ev.leak_free is decides
    assert ev.promote is decides and (final is not None) is decides, ev.reason
    if not decides:
        assert "şampiyon sızıntısız değerlendirilemedi" in ev.reason and f"{days:.1f} gün < 6)" in ev.reason
        assert ev.variants["a"]["scores"]["n1"] > 0                  # skorlar yine raporda


def test_champion_train_to_from_registry_or_version_name():
    tkm = RegistryVersion("2026.12.18.1135", True, None, None,
                          {"source": ms.SOURCE_TKM, "train_to": "2026-12-18 11:00:00+00:00"})
    assert rt.champion_train_to(tkm.version, tkm) == pd.Timestamp("2026-12-18 11:00", tz="UTC")
    det = RegistryVersion("1.0.0", True, None, None, {"source": ms.SOURCE_DETECTOR})
    assert rt.champion_train_to("1.0.0", det) is None and rt.champion_train_to("1.0.0", None) is None
    # registry satırı yok: sürüm adı (eğitim anı) üst sınır
    assert rt.champion_train_to("2026.12.20.0200", None) == pd.Timestamp("2026-12-20 02:00", tz="UTC")
    assert rt.champion_train_to("elle", None) is None


def test_variant_b_needs_extra_samples():
    truth = _truth("2026-08-01", 140, seed=2)
    recent = truth[truth.index >= "2026-11-01"]
    # Ağustos'tan yalnız kurtarılmış 3 saatlik günler: tam gün kuralıyla hiç yokmuş gibi, (b) aday bile değil
    sparse = truth[(truth.index < "2026-09-01") & (truth.index.hour < 3)]
    ev, _, _ = _evaluate(truth, champion_bias=6.0, speed=pd.concat([sparse, recent]))
    assert set(ev.variants) == {"a"} and ev.variants["a"]["train_from"] == recent.index.min().isoformat()
    # Ağustos tam: (b) ayrı eğitilir ve karşılaştırılır
    ev, _, made = _evaluate(truth, champion_bias=6.0)
    assert "scores" in ev.variants["b"] and ev.variants["b"]["samples"] > ev.variants["a"]["samples"]
    assert ev.variants["b"]["days"] > ev.variants["a"]["days"]


def test_partial_days_change_neither_decision_nor_scores():
    """Pi, 2026-12-18: yerel kopyalardan kurtarılan günde 3 saatlik günler (11-12, 11-13) kararı değiştirdi."""
    truth = _truth("2026-10-01", 60, seed=4)
    gap = (truth.index >= "2026-10-12") & (truth.index < "2026-10-14")
    base = truth[~gap]
    recovered = truth[gap & np.isin(truth.index.hour, [11, 12, 13])]
    early = pd.Series(99.0, index=pd.DatetimeIndex(["2026-09-20 11:00", "2026-09-20 12:00", "2026-09-21 11:00"],
                                                   tz="UTC"))
    partial = pd.concat([early, base, recovered]).sort_index()
    assert td.fit_state(partial).seasonal_mean != td.fit_state(base).seasonal_mean   # maskesiz fark ederdi

    runs = [_evaluate(truth, champion_bias=8.0, challenger=lambda t: Ridge(), speed=s) for s in (base, partial)]
    (ev_base, final_base, _), (ev_partial, final_partial, _) = runs
    assert ev_base.winner == bt.CHALLENGER, ev_base.reason
    assert asdict(ev_base) == asdict(ev_partial)
    assert final_base.samples == final_partial.samples
    np.testing.assert_array_equal(final_base.model.w, final_partial.model.w)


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


def _v(version, active=False, source=ms.SOURCE_TKM, days_ago=0, kind=None):
    metrics = {"source": source} | ({"kind": kind} if kind else {})
    return RegistryVersion(version, active, datetime(2026, 12, 20, tzinfo=UTC) - timedelta(days=days_ago),
                           None, metrics)


def test_loader_returns_profile_kind_and_newest_fallback_ignores_profiles(loader_env):
    models_dir, loaded = loader_env
    profile = ProfileTrafficModel("2026.12.27.0200")
    idx = pd.date_range("2026-11-01 21:00", periods=24 * 14, freq="h", tz="UTC")
    local = idx.tz_convert("Europe/Istanbul")
    y = pd.Series(40.0 + local.hour + local.dayofweek, index=idx)
    profile.train(td.Calendar.of(idx).features, y, holdout=0)
    files = ms.save_version(profile, _FE(), models_dir, "KUMKAPI", "2026.12.27.0200", family="lightgbm",
                            kind=ms.KIND_PROFILE)
    assert [f.name for f in files[:2]] == ["lightgbm_KUMKAPI_2026.12.27.0200.profile.joblib",
                                           "lightgbm_KUMKAPI_2026.12.27.0200_features.joblib"]
    assert ms.features_path_for(files[0], "lightgbm") == files[1]

    row = _v("2026.12.27.0200", True, kind=ms.KIND_PROFILE)
    assert row.kind == ms.KIND_PROFILE and row.as_active().is_profile
    model, _ = model_loader.load_model_for_location("KUMKAPI", row.as_active())
    assert isinstance(model, ProfileTrafficModel) and model.version == "2026.12.27.0200" and loaded == []
    # PredictionService'in kullandığı yol: canlı satır → hedef saatin tablo hücresi (lag'ler yok sayılır)
    fe = td.fit_state(y)
    t = datetime(2026, 12, 29, 7, tzinfo=UTC)                      # yerel Salı 10:00
    X = fe.make_prediction_row(ts=t, y_history=y, weather={"RAIN_MM": 5.0}, holiday=False)
    assert model.predict(X) == [pytest.approx(40 + 10 + 1)]
    X = fe.make_prediction_row(ts=t, y_history=y, holiday=True)
    assert model.predict(X) == [pytest.approx(40 + 10 + 6)]       # tatil/arife → Pazar
    # registry'de aktif satır yokken en yeni dosyaya düşüş profil seçmez (imajdaki 1.0.0)
    model, _ = model_loader.load_model_for_location("KUMKAPI", None)
    assert model.version == "1.0.0" and loaded == ["lightgbm_KUMKAPI_1.0.0.lgbm.joblib"]
    assert ms.find_version(ms.model_roots(models_dir), "lightgbm", "KUMKAPI", "2026.12.27.0200") is None
    assert ms.find_version(ms.model_roots(models_dir), "lightgbm", "KUMKAPI", "2026.12.27.0200",
                           ms.KIND_PROFILE) == files[0]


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
        return next((v.as_active() for v in self.rows.get(loc_id, []) if v.is_active), None)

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
        self.verified_at = at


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
    verified_at = datetime(2026, 12, 18, 11, 36, 11, tzinfo=UTC)

    async def ok(files, remote_dir, settings):
        sent.append((remote_dir, sorted(f.name for f in files)))
        return []

    async def mismatch(files, remote_dir, settings):
        return ["lightgbm_KUMKAPI_v1.lgbm.joblib"]

    async def boom(files, remote_dir, settings):
        raise RuntimeError("quota")

    clock = [verified_at]
    assert await rt.backup_one(repo, 1, "KUMKAPI", "v1", tmp_path, "lightgbm", archive, ok,
                               clock=lambda: clock[0]) == "doğrulandı"
    assert sent[0][0] == "b2:traffic-archive/models/KUMKAPI/v1" and len(sent[0][1]) == 4
    assert repo.calls == [("verified", 1, "v1")]
    # turun başlangıcı değil, listelemenin yüklemeyi doğruladığı an (madde 7)
    assert repo.verified_at == verified_at
    assert (await rt.backup_one(repo, 1, "KUMKAPI", "v1", tmp_path, "lightgbm", archive, mismatch)
            ).startswith("doğrulanamadı")
    assert (await rt.backup_one(repo, 1, "KUMKAPI", "v1", tmp_path, "lightgbm", archive, boom)
            ).startswith("başarısız: RuntimeError")
    assert await rt.backup_one(repo, 1, "KUMKAPI", "v9", tmp_path, "lightgbm", archive, ok) == "dosya yok"
    assert repo.calls == [("verified", 1, "v1")]

    # profil sürümü: aynı ailede, kendi uzantısıyla yedeklenir
    profile = ProfileTrafficModel("p1")
    idx = pd.date_range("2026-11-01", periods=48, freq="h", tz="UTC")
    profile.train(td.Calendar.of(idx).features, pd.Series(50.0, index=idx), holdout=0)
    ms.save_version(profile, _FE(), tmp_path, "KUMKAPI", "p1", family="lightgbm", kind=ms.KIND_PROFILE)
    assert await rt.backup_one(repo, 1, "KUMKAPI", "p1", tmp_path, "lightgbm", archive, ok) == "doğrulandı"
    assert sent[-1][1] == ["lightgbm_KUMKAPI_p1.profile.joblib", "lightgbm_KUMKAPI_p1.profile.joblib.sha256",
                           "lightgbm_KUMKAPI_p1_features.joblib", "lightgbm_KUMKAPI_p1_features.joblib.sha256"]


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


def test_summary_shows_backfill_and_b2_missing_days():
    report = _report([rt.KEPT])
    report.backfill = {"missing_before": 900, "missing_after": 850, "filled": {"local_archive": 6, "b2": 44},
                       "local_days": [], "b2_days": ["2026-07-31", "2026-07-30"],
                       "b2_missing_days": [{"day": "2026-11-13", "hours": 3}, {"day": "2026-08-11", "hours": 3}]}
    text_ = report.summary()
    assert "Derin geçmiş: 50 saat dolduruldu, eksik 850 saat" in text_
    assert "B2'de eksik gün 2 (2026-08-11 → 2026-11-13, < 20 saat dosyası, 120 gün denenmez)" in text_
    report.backfill = {"error": "RuntimeError: x"}
    assert "Derin geçmiş: hata — RuntimeError: x" in report.summary()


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
