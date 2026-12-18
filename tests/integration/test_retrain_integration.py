"""Faz 5 gerçek dev DB ile (pytest -m integration): model_registry, yeniden eğitim akışı, tahmin metrikleri.

Gereken: docker/docker-compose.dev.yml timescaledb (5433), migration 0020. Yazmalar tek transaction'da yapılıp
geri alınır; sentetik lokasyon ZZ_FAZ5 ve 2020 tarihleri gerçek veriyle çakışmaz.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import joblib
import numpy as np
import pandas as pd
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from config.settings import get_settings
from src.data.repositories.model_registry_repository import ModelRegistryRepository
from src.services import forecast_metrics as fm
from src.services import model_store as ms
from src.services import retrain as rt

pytestmark = pytest.mark.integration

UTC = timezone.utc
CODE = "ZZ_FAZ5"
START = datetime(2020, 1, 1, tzinfo=UTC)


@pytest.fixture
async def session_factory():
    engine = create_async_engine(get_settings().db.url)
    try:
        conn = await engine.connect()
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"Dev DB erişilemiyor: {type(exc).__name__}")
    trans = await conn.begin()
    if not await conn.scalar(text(
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_name = 'model_registry' AND column_name = 'backup_verified_at'"
    )):
        await trans.rollback()
        await conn.close()
        await engine.dispose()
        pytest.skip("model_registry.backup_verified_at yok — önce python -m src.scripts.migrate")
    factory = async_sessionmaker(bind=conn, class_=AsyncSession, expire_on_commit=False,
                                 join_transaction_mode="create_savepoint")
    try:
        yield factory
    finally:
        await trans.rollback()
        await conn.close()
        await engine.dispose()


async def _location(factory) -> int:
    async with factory() as session:
        loc_id = await session.scalar(text(
            "INSERT INTO traffic_locations (name, code, lat, lon, type, is_active, segment_ids) "
            "VALUES ('Faz 5 test', :c, 41.0, 29.0, 'highway', TRUE, '{990001}') RETURNING id"
        ), {"c": CODE})
        await session.commit()
    return int(loc_id)


def _truth(days: int) -> pd.Series:
    rng = np.random.default_rng(5)
    idx = pd.date_range(START, periods=days * 24, freq="h", tz="UTC")
    hour = idx.tz_convert("Europe/Istanbul").hour
    level = np.repeat(rng.normal(0, 8, days), 24)
    return pd.Series(65 + 15 * np.sin(2 * np.pi * (hour - 9) / 24) + level, index=idx)


async def _measurements(factory, loc_id: int, series: pd.Series) -> None:
    rows = [{"t": t.to_pydatetime(), "l": loc_id, "v": float(v)} for t, v in series.items()]
    async with factory() as session:
        await session.execute(text(
            "INSERT INTO traffic_measurements (time, location_id, average_speed, direction, source) "
            "VALUES (:t, :l, :v, 'avrupa_to_anadolu', 'tkm_segment')"
        ), rows)
        await session.commit()


async def test_registry_one_active_and_pending_backups(session_factory):
    loc_id = await _location(session_factory)
    async with session_factory() as session:
        repo = ModelRegistryRepository(session, "lightgbm")
        await repo.register(loc_id, CODE, "1.0.0", {"source": ms.SOURCE_DETECTOR},
                            trained_at=datetime(2020, 1, 1, tzinfo=UTC))
        assert await repo.activate(loc_id, "1.0.0")
        await repo.register(loc_id, CODE, "2020.02.01.0200", {"source": ms.SOURCE_TKM},
                            trained_at=datetime(2020, 2, 1, tzinfo=UTC))
        assert await repo.activate(loc_id, "2020.02.01.0200")
        await session.commit()

        versions = await repo.versions(loc_id)
        assert [(v.version, v.is_active) for v in versions] == [("2020.02.01.0200", True), ("1.0.0", False)]
        assert (await repo.active_by_location())[loc_id] == ms.ActiveModel("2020.02.01.0200", ms.SOURCE_TKM)
        artifact = await session.scalar(text(
            "SELECT artifact_path FROM model_registry WHERE location_id = :l AND version = '2020.02.01.0200'"
        ), {"l": loc_id})
        assert artifact == "lightgbm/lightgbm_ZZ_FAZ5_2020.02.01.0200.lgbm.joblib"
        # aynı lokasyonda ikinci aktif satır index'e takılır
        with pytest.raises(Exception, match="uq_model_registry_one_active"):
            async with session.begin_nested():
                await session.execute(text(
                    "UPDATE model_registry SET is_active = TRUE WHERE location_id = :l AND version = '1.0.0'"
                ), {"l": loc_id})

        pending = [p for p in await repo.pending_backups() if p[0] == loc_id]
        assert pending == [(loc_id, CODE, "2020.02.01.0200")]          # dedektör sürümü yedeklenmez
        await repo.mark_backup_verified(loc_id, "2020.02.01.0200", datetime(2020, 2, 1, 3, tzinfo=UTC))
        assert [p for p in await repo.pending_backups() if p[0] == loc_id] == []
        await repo.delete(loc_id, "2020.02.01.0200")                   # aktif: silinmez
        assert len(await repo.versions(loc_id)) == 2


class Oracle:
    name = "lightgbm"

    def __init__(self, truth: pd.Series, bias: float = 0.0, version: str = "fake") -> None:
        local = truth.index.tz_convert("Europe/Istanbul")
        self.table = {(t.month % 12, t.day % 31, t.hour): v for t, v in zip(local, truth.to_numpy(), strict=True)}
        self.bias = bias
        self.version = version

    def train(self, X, y, holdout=0.2):
        self.n = len(X)

    @staticmethod
    def _idx(s, c, period):
        return np.rint(np.mod(np.arctan2(s, c), 2 * np.pi) * period / (2 * np.pi)).astype(int) % period

    def predict(self, X):
        m = self._idx(X["month_sin"].to_numpy(), X["month_cos"].to_numpy(), 12)
        d = self._idx(X["day_sin"].to_numpy(), X["day_cos"].to_numpy(), 31)
        h = self._idx(X["hour_sin"].to_numpy(), X["hour_cos"].to_numpy(), 24)
        return [self.table.get(k, 60.0) + self.bias for k in zip(m, d, h, strict=True)]

    def save(self, path):
        joblib.dump({"bias": self.bias}, path)


def _settings(models_dir: Path, tmp: Path, keep: int = 3):
    return SimpleNamespace(
        retrain=SimpleNamespace(history_start=date(2020, 1, 1), min_history_days=28, backtest_days=14,
                                recent_days=90, min_improvement=0.02, min_samples=168, keep_versions=keep,
                                b2_days_per_run=0),
        prediction=SimpleNamespace(default_model="lightgbm"),
        app=SimpleNamespace(models_dir=str(models_dir)),
        segment_forecast=SimpleNamespace(tmp_dir=str(tmp)),
        archive=SimpleNamespace(enabled=True, b2_remote="b2:test-bucket"),
    )


def _no_weather(lat, lon, start, end, cache_dir):
    local = pd.date_range(start, pd.Timestamp(end) + pd.Timedelta(hours=23), freq="h")
    return pd.DataFrame({"datetime_hour": local, "RAIN_MM": 0.0, "SNOWFALL_CM": 0.0})


async def test_run_retrain_promotes_registers_backs_up_and_prunes(session_factory, tmp_path):
    loc_id = await _location(session_factory)
    truth = _truth(45)
    await _measurements(session_factory, loc_id, truth)
    models_dir = tmp_path / "models"
    uploads = []
    champions = []

    async def backup(files, remote_dir, archive):
        uploads.append(remote_dir)
        return []

    def load_champion(code, active):
        champions.append(active)
        return Oracle(truth, bias=6.0), rt.fit_state(truth)

    async def once(now):
        return await rt.run_retrain(
            session_factory, _settings(models_dir, tmp_path), now, codes=[CODE],
            fetch=_no_weather, make_model=lambda: Oracle(truth), load_champion=load_champion, backup=backup,
        )

    now = datetime(2020, 2, 15, 2, tzinfo=UTC)
    report = await once(now)
    assert report.error is None and not report.failed, report.summary()
    (result,) = report.results
    assert result.status == rt.PROMOTED and result.new_version == "2020.02.15.0200", result.line()
    assert result.backup == "doğrulandı" and uploads == ["b2:test-bucket/models/ZZ_FAZ5/2020.02.15.0200"]
    assert champions == [None]                         # registry'de sürüm yoktu (imajda da dosya yok)
    assert len(ms.version_files(models_dir, "lightgbm", CODE, "2020.02.15.0200")) == 4
    assert result.evaluation["history_days"] == 45 and result.evaluation["chosen"] == "a"
    async with session_factory() as session:
        repo = ModelRegistryRepository(session, "lightgbm")
        (v,) = await repo.versions(loc_id)
        assert v.is_active and v.source == ms.SOURCE_TKM and v.backup_verified_at is not None
        assert v.metrics["backtest"]["mae1"] < 0.01 and v.metrics["champion"]["mae1"] == pytest.approx(6.0)
        assert v.metrics["train_samples"] > 0 and v.metrics["variant"] == "a"

    for week in range(1, 4):
        report = await once(now + timedelta(days=7 * week))
        assert report.results[0].status == rt.PROMOTED, report.results[0].line()
    assert report.pruned == ["ZZ_FAZ5@2020.02.15.0200"]
    assert champions[-1] == ms.ActiveModel("2020.02.29.0200", ms.SOURCE_TKM)
    async with session_factory() as session:
        versions = await ModelRegistryRepository(session, "lightgbm").versions(loc_id)
    assert [v.version for v in versions] == ["2020.03.07.0200", "2020.02.29.0200", "2020.02.22.0200"]
    assert ms.version_files(models_dir, "lightgbm", CODE, "2020.02.15.0200") == []


async def test_dry_run_writes_nothing(session_factory, tmp_path):
    loc_id = await _location(session_factory)
    truth = _truth(45)
    await _measurements(session_factory, loc_id, truth)
    models_dir = tmp_path / "models"
    uploads = []

    async def backup(files, remote_dir, archive):
        uploads.append(remote_dir)
        return []

    report = await rt.run_retrain(
        session_factory, _settings(models_dir, tmp_path), datetime(2020, 2, 15, 2, tzinfo=UTC), codes=[CODE],
        dry_run=True, fetch=_no_weather, make_model=lambda: Oracle(truth),
        load_champion=lambda code, active: (Oracle(truth, bias=6.0), rt.fit_state(truth)), backup=backup,
    )
    (result,) = report.results
    assert result.status == rt.WOULD_PROMOTE and result.new_version is None, result.line()
    assert report.champions_registered == [] and uploads == []
    assert not models_dir.exists() or not any(models_dir.rglob("*"))
    async with session_factory() as session:
        assert await ModelRegistryRepository(session, "lightgbm").versions(loc_id) == []


async def test_run_retrain_skips_short_history(session_factory, tmp_path):
    loc_id = await _location(session_factory)
    await _measurements(session_factory, loc_id, _truth(20))
    report = await rt.run_retrain(session_factory, _settings(tmp_path / "m", tmp_path),
                                  datetime(2020, 1, 25, tzinfo=UTC), codes=[CODE], fetch=_no_weather)
    (result,) = report.results
    assert result.status == rt.SKIPPED and result.detail == "geçmiş 20/28 gün"
    assert not report.failed


async def test_forecast_metrics_latest_non_degraded_prediction(session_factory):
    loc_id = await _location(session_factory)
    day = date(2020, 3, 10)
    t0 = fm.local_midnight(day).astimezone(UTC)
    actual = pd.Series({pd.Timestamp(t0 + timedelta(hours=h)): 50.0 + h for h in range(24)})
    await _measurements(session_factory, loc_id, actual)
    preds = []
    for t, v in actual.items():
        t = t.to_pydatetime()
        for h, err in ((1, 2.0), (6, 4.0), (24, 8.0)):
            preds.append({"c": t - timedelta(hours=h), "t": t, "h": h, "p": v + err, "conf": 0.85, "ver": "v2"})
        # daha eski üretim (farklı hata) ve degraded tahmin sayılmaz
        preds.append({"c": t - timedelta(hours=2), "t": t, "h": 1, "p": v + 30.0, "conf": 0.85, "ver": "v1"})
        preds.append({"c": t - timedelta(minutes=30), "t": t, "h": 1, "p": v + 50.0, "conf": 0.3, "ver": "v2"})
    async with session_factory() as session:
        await session.execute(text(
            "INSERT INTO predictions (created_at, target_time, location_id, horizon_hours, predicted_speed, "
            "density_index, confidence, model_name, model_version) "
            "VALUES (:c, :t, :l, :h, :p, 0.5, :conf, 'lightgbm', :ver)"
        ), [{**p, "l": loc_id} for p in preds])
        await session.commit()

    now = datetime(2020, 3, 11, 5, 15, tzinfo=UTC)
    async with session_factory() as session:
        out = await fm.compute_metrics(session, now)
        await session.commit()
        assert out["to"] == "2020-03-10" and out["rows"] == 3
        rows = (await session.execute(text(
            "SELECT horizon_hours, model_version, n, mae_kmh FROM location_forecast_metrics "
            "WHERE location_id = :l ORDER BY horizon_hours"
        ), {"l": loc_id})).all()
        assert [(r.horizon_hours, r.model_version, r.n, round(r.mae_kmh, 6)) for r in rows] == [
            (1, "v2", 24, 2.0), (6, "v2", 24, 4.0), (24, "v2", 24, 8.0)]
        again = await fm.compute_metrics(session, now)               # idempotent
        assert again["rows"] == 3 and again["removed"] == 0
        lines = await fm.summary_lines(session, day)
        assert f"  • {CODE} 2.0/4.0/8.0 (n 24)" in lines
        stats = [s for s in await fm.window_stats(session, day) if s.code == CODE]
        assert {(s.horizon, s.n_recent, s.n_base) for s in stats} == {(1, 24, 0), (6, 24, 0), (24, 24, 0)}
