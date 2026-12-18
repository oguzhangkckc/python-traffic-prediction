"""PredictionService: lag kaynağı yalnız traffic_measurements; eski/boş veride degraded mod."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pytest

from src.core.entities.models import TrafficLocation, TrafficMeasurement, WeatherData
from src.data.preprocessors.feature_engineer import TrafficFeatureEngineer
from src.services.prediction_service import (
    DEGRADED_CONFIDENCE,
    NORMAL_CONFIDENCE,
    PredictionService,
)

UTC = timezone.utc
NOW = datetime(2026, 12, 16, 10, 7, 33, tzinfo=UTC)
HOUR0 = datetime(2026, 12, 16, 10, tzinfo=UTC)
HORIZONS = [1, 2, 3, 6, 12, 24]


class TrafficRepo:
    def __init__(self, measurements: list[TrafficMeasurement]) -> None:
        self.measurements = measurements
        self.calls: list[tuple] = []

    async def get_location_by_code(self, code):
        return TrafficLocation(id=1, name="FSM", code=code, lat=41.09, lon=29.05)

    async def get_measurements(self, location_id, start, end):
        self.calls.append((start, end))
        return [m for m in self.measurements if start <= m.time <= end]

    async def get_latest_measurement(self, location_id):
        raise AssertionError("eski ölçüm penceresine düşme yolu kaldırıldı")


class PredictionRepo:
    def __init__(self) -> None:
        self.saved = []

    async def get_predictions_for_time_range(self, *args, **kwargs):
        raise AssertionError("tahminler lag olarak kullanılmamalı")

    async def save_predictions_bulk(self, predictions):
        self.saved.extend(predictions)
        return len(predictions)


class WeatherRepo:
    async def save_weather_bulk(self, items):
        return len(items)


class WeatherClient:
    def __init__(self, forecasts=None) -> None:
        self.forecasts = forecasts or []

    async def fetch_forecast(self, lat, lon, hours_ahead=24):
        return list(self.forecasts)


class Cache:
    def __init__(self) -> None:
        self.data = {}

    @staticmethod
    def prediction_key(code, horizon):
        return f"prediction:{code}:{horizon}h"

    async def set(self, key, value):
        self.data[key] = value


class Model:
    name = "fake"
    version = "1"

    def __init__(self) -> None:
        self.rows = []

    def predict(self, X):
        self.rows.append(X.iloc[0].to_dict())
        return np.array([50.0 + X["RAIN_MM"].iloc[0]])


def _measure(hours_ago: int, speed: float = 60.0) -> TrafficMeasurement:
    return TrafficMeasurement(
        time=HOUR0 - timedelta(hours=hours_ago), location_id=1, average_speed=speed, source="tkm_segment",
    )


def _service(measurements, forecasts=None):
    fe = TrafficFeatureEngineer()
    fe.seasonal_mean = {(h, d): 70.0 for h in range(24) for d in range(7)}
    model = Model()
    traffic = TrafficRepo(measurements)
    preds = PredictionRepo()
    cache = Cache()
    svc = PredictionService(
        traffic_repo=traffic, weather_repo=WeatherRepo(), prediction_repo=preds,
        weather_client=WeatherClient(forecasts), cache=cache,
        model_loader=lambda code, active=None: (model, fe), max_data_age_hours=3,
    )
    return svc, SimpleNamespace(model=model, traffic=traffic, preds=preds, cache=cache)


async def test_empty_measurements_never_reads_predictions_and_is_degraded(caplog):
    svc, w = _service([])
    with caplog.at_level(logging.WARNING):
        out = await svc.generate_predictions_for_location("FSM_AVRUPA", HORIZONS, now=NOW)
    assert [p.horizon_hours for p in out] == HORIZONS
    assert all(p.degraded and p.confidence == DEGRADED_CONFIDENCE for p in out)
    assert [p.target_time for p in out] == [HOUR0 + timedelta(hours=h) for h in HORIZONS]
    assert len(w.model.rows) == 25                       # şimdiki saat + 24 adım
    assert "degraded tahmin" in caplog.text
    assert w.cache.data["prediction:FSM_AVRUPA:1h"]["degraded"] is True


async def test_fresh_measurements_are_used(caplog):
    svc, w = _service([_measure(h, 40.0 + h) for h in range(1, 169)])
    with caplog.at_level(logging.INFO):
        out = await svc.generate_predictions_for_location("FSM_AVRUPA", HORIZONS, now=NOW)
    assert "gerçek ölçüm kullanıldı" in caplog.text
    assert all(not p.degraded and p.confidence == NORMAL_CONFIDENCE for p in out)
    # son ölçüm 09:00 → özyineleme 10:00'dan başlar; ilk satırın lag_1'i gerçek 09:00 değeri
    assert len(w.model.rows) == 25
    assert w.model.rows[0]["GIDISHIZ_lag_1"] == 41.0
    assert w.model.rows[0]["GIDISHIZ_lag_24"] == 64.0
    assert w.traffic.calls == [(HOUR0 - timedelta(hours=168), NOW)]


async def test_gap_within_limit_is_bridged_recursively():
    svc, w = _service([_measure(h) for h in range(2, 100)])   # son ölçüm 08:00 (2 sa 7 dk önce)
    out = await svc.generate_predictions_for_location("FSM_AVRUPA", [1], now=NOW)
    assert not out[0].degraded
    assert len(w.model.rows) == 3                        # 09:00 ve 10:00 ara adım, 11:00 ufuk 1
    assert w.model.rows[1]["GIDISHIZ_lag_1"] == 50.0     # 09:00 tahmini lag'e beslendi


@pytest.mark.parametrize("hours_ago", [4, 30])
async def test_stale_measurements_degrade_but_keep_real_long_lags(hours_ago):
    svc, w = _service([_measure(h, 33.0) for h in range(hours_ago, 169)])
    out = await svc.generate_predictions_for_location("FSM_AVRUPA", [1, 24], now=NOW)
    assert all(p.degraded and p.confidence == DEGRADED_CONFIDENCE for p in out)
    first = w.model.rows[0]                             # 10:00 için
    assert first["GIDISHIZ_lag_1"] == 70.0              # yok → seasonal_mean
    assert first["GIDISHIZ_lag_168"] == 33.0            # bir hafta önce gerçek veri var


async def test_hourly_weather_forecast_is_matched():
    forecasts = [
        WeatherData(time=(HOUR0 + timedelta(hours=h)).astimezone(timezone(timedelta(hours=3))),
                    location_id=0, precipitation=float(h), snowfall=0.0, is_forecast=True)
        for h in range(0, 26)
    ]
    svc, w = _service([_measure(h) for h in range(1, 169)], forecasts)
    out = await svc.generate_predictions_for_location("FSM_AVRUPA", [1, 6], now=NOW)
    assert {p.horizon_hours: p.predicted_speed for p in out} == {1: 51.0, 6: 56.0}
