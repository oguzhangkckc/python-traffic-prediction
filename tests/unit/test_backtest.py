"""Faz 5: eğitim verisi örnek kuralı, backtest'in canlıyla eşdeğerliği ve terfi kuralı."""

from __future__ import annotations

import os
import time
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from src.data.preprocessors.holiday_calendar import is_holiday
from src.services import backtest as bt
from src.services import training_data as td


class LinearModel:
    """Özelliklerin sabit doğrusal birleşimi: özyinelemenin her yolunu (lag, rolling, takvim, hava) kullanır."""

    name = "fake"
    version = "0"
    W = {
        "GIDISHIZ_lag_1": 0.45, "GIDISHIZ_lag_2": 0.1, "GIDISHIZ_lag_3": -0.05, "GIDISHIZ_lag_24": 0.15,
        "GIDISHIZ_lag_48": 0.05, "GIDISHIZ_lag_168": 0.1, "GIDISHIZ_roll24": 0.1, "GIDISHIZ_roll168": 0.08,
        "hour_sin": 6.0, "hour_cos": -4.0, "dow_sin": 1.5, "month_cos": 0.7, "day_sin": 0.3,
        "RAIN_MM": -3.0, "SNOWFALL_CM": -5.0, "TATİL": 7.0,
    }

    def predict(self, X: pd.DataFrame) -> list[float]:
        out = np.full(len(X), 2.0)
        for col, w in self.W.items():
            out = out + w * X[col].to_numpy(dtype=float)
        return list(out)


def _series(start: str, days: int, seed: int = 1, drop: float = 0.1) -> pd.Series:
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=days * 24, freq="h", tz="UTC")
    hour = idx.tz_convert("Europe/Istanbul").hour
    speed = 60 + 20 * np.sin(2 * np.pi * (hour - 8) / 24) + rng.normal(0, 4, len(idx))
    s = pd.Series(speed, index=idx)
    keep = rng.random(len(idx)) > drop
    return s[keep]


def _live_forecast(model, fe, measured: pd.Series, weather: pd.DataFrame, c: pd.Timestamp) -> list[float]:
    """PredictionService.generate_predictions_for_location'ın özyinelemesi (ilk adım c, son gerçek c-1)."""
    hour = pd.Timedelta(hours=1)
    y_rec = measured[(measured.index >= c - 168 * hour) & (measured.index <= c - hour)].copy()
    out = []
    for step in range(bt.STEPS):
        t = c + step * hour
        w = {"RAIN_MM": float(weather.loc[t, "RAIN_MM"]), "SNOWFALL_CM": float(weather.loc[t, "SNOWFALL_CM"])}
        X = fe.make_prediction_row(ts=t.to_pydatetime(), y_history=y_rec, weather=w, holiday=is_holiday(t))
        p = max(0.0, model.predict(X)[0])
        y_rec[t] = p
        out.append(p)
    return out


def test_recursive_forecast_matches_live_make_prediction_row():
    measured = _series("2026-10-01", 36)
    # bir günlük kesinti: lag/rolling'in seasonal_mean'e düştüğü yol
    measured = measured[(measured.index < "2026-10-26 05:00") | (measured.index >= "2026-10-27 09:00")]
    fe = td.fit_state(measured)
    end = pd.Timestamp("2026-11-05 00:00", tz="UTC")
    grid = td.hourly_grid(measured.index.min(), end + bt.STEPS * pd.Timedelta(hours=1))
    y = measured.reindex(grid)
    rng = np.random.default_rng(3)
    weather = pd.DataFrame({"RAIN_MM": rng.exponential(0.3, len(grid)) * (rng.random(len(grid)) < 0.2),
                            "SNOWFALL_CM": 0.0}, index=grid)
    calendar = td.Calendar.of(grid)
    window = bt.backtest_window(y, pd.Timestamp("2026-10-25", tz="UTC"), end)
    assert window.size > 100

    fast = bt.recursive_forecast(LinearModel(), fe, y, weather, calendar, window)
    starts = grid[window.positions]
    picks = [0, 7, window.size // 3, window.size // 2, window.size - 1,
             starts.get_loc(pd.Timestamp("2026-10-28 20:00", tz="UTC"))]   # 29 Ekim (tatil) adımları
    for i in picks:
        c = starts[i]
        slow = _live_forecast(LinearModel(), fe, measured, weather, c)
        np.testing.assert_allclose(fast[i], slow, rtol=0, atol=1e-9, err_msg=str(c))


def test_backtest_window_requires_previous_hour_and_scores_inside_window():
    idx = pd.date_range("2026-11-01", periods=400, freq="h", tz="UTC")
    y = pd.Series(np.arange(400, dtype=float), index=idx)
    y.iloc[200] = np.nan
    lo, hi = idx[190], idx[250]
    w = bt.backtest_window(y, lo, hi)
    starts = idx[w.positions]
    assert idx[201] not in starts                     # c-1 = 200 ölçülmemiş
    assert starts.min() == lo and starts.max() == idx[249]
    assert np.isnan(w.actual[24][starts.get_loc(idx[240])])   # hedef 264 pencere dışında
    assert w.actual[1][starts.get_loc(idx[190])] == 191


def test_build_features_rolling_excludes_current_hour_and_no_interpolation():
    measured = _series("2026-11-01", 12, drop=0.0)
    grid = td.hourly_grid(measured.index.min(), measured.index.max() + pd.Timedelta(hours=1))
    y = measured.reindex(grid)
    fe = td.fit_state(y)
    weather = pd.DataFrame({"RAIN_MM": 0.0, "SNOWFALL_CM": 0.0}, index=grid)
    cal = td.Calendar.of(grid)
    base = td.build_features(y, weather, cal, fe).frame
    t = grid[200]
    y2 = y.copy()
    y2[t] = 999.0
    changed = td.build_features(y2, weather, cal, fe).frame
    assert changed.loc[t, "GIDISHIZ_roll24"] == base.loc[t, "GIDISHIZ_roll24"]
    assert changed.loc[grid[201], "GIDISHIZ_roll24"] != base.loc[grid[201], "GIDISHIZ_roll24"]
    assert base.loc[t, "GIDISHIZ_roll24"] == pytest.approx(y.iloc[200 - 24:200].mean())
    assert base.loc[t, "GIDISHIZ_lag_24"] == y.iloc[176]


def test_sample_rule_lags_and_rolling_coverage():
    measured = _series("2026-11-01", 12, drop=0.0)
    grid = td.hourly_grid(measured.index.min(), measured.index.max() + pd.Timedelta(hours=1))
    y = measured.reindex(grid)
    weather = pd.DataFrame({"RAIN_MM": 0.0, "SNOWFALL_CM": 0.0}, index=grid)
    cal = td.Calendar.of(grid)
    t = 230
    y_gap = y.copy()
    y_gap.iloc[t - 24] = np.nan                       # lag_24 eksik
    ff = td.build_features(y_gap, weather, cal, td.fit_state(y_gap))
    assert not ff.valid.iloc[t]
    assert ff.valid.iloc[t + 1]
    assert not ff.valid.iloc[:168].any()              # ilk hafta lag_168 yok

    # roll24 penceresinde 6 eksik (%75 kapsama) geçerli, 7 eksik değil; lag'lere denk gelmeyen saatler
    for missing, ok in ((6, True), (7, False)):
        y_cov = y.copy()
        y_cov.iloc[t - 4 - missing:t - 4] = np.nan
        ff = td.build_features(y_cov, weather, cal, td.fit_state(y_cov))
        assert bool(ff.valid.iloc[t]) is ok

    # kurtarılan, birkaç saatlik gün: lag'leri kopuk, örnek olmaz
    y_short = y.copy()
    y_short.iloc[100:] = np.nan
    y_short.iloc[250:253] = [50.0, 51.0, 52.0]
    ff = td.build_features(y_short, weather, cal, td.fit_state(y_short))
    assert not ff.valid.iloc[100:].any()


def test_history_days_counts_local_days_with_enough_hours():
    idx = pd.date_range("2026-11-01 21:00", periods=24 * 3, freq="h", tz="UTC")   # yerel 00:00'dan 3 gün
    s = pd.Series(50.0, index=idx)
    assert td.history_days(s) == 3
    assert td.history_days(s.drop(idx[24:29])) == 2   # ikinci gün 19 saat


def test_weather_frame_aligns_local_archive_to_utc_and_clips_to_yesterday():
    calls = []

    def fake_fetch(lat, lon, start, end, cache_dir):
        calls.append((lat, lon, start, end))
        local = pd.date_range(start, pd.Timestamp(end) + pd.Timedelta(hours=23), freq="h")
        rain = [1.5 if (t.hour == 3 and t.day == 2) else 0.0 for t in local]
        rain[5] = None
        return pd.DataFrame({"datetime_hour": local.strftime("%Y-%m-%d %H:%M:%S"), "RAIN_MM": rain,
                             "SNOWFALL_CM": 0.0})

    grid = pd.date_range("2026-11-01 00:00", periods=24 * 5, freq="h", tz="UTC")
    frame, missing = td.weather_frame(41.01234, 28.98765, grid, date(2026, 11, 4), None, fetch=fake_fetch)
    assert calls == [(41.01, 28.99, "2026-11-01", "2026-11-03")]
    assert frame.loc[pd.Timestamp("2026-11-02 00:00", tz="UTC"), "RAIN_MM"] == 1.5   # yerel 03:00
    assert missing == 1                               # yerel 11-01 05:00 boş; dün sonrası eksik sayılmaz
    assert frame.loc[pd.Timestamp("2026-11-04 12:00", tz="UTC"), "RAIN_MM"] == 0.0
    assert not frame.isna().any().any()


def test_prune_weather_cache(tmp_path):
    old, new = tmp_path / "weather_1.csv", tmp_path / "weather_2.csv"
    old.write_text("x")
    new.write_text("x")
    past = time.time() - 30 * 86400
    os.utime(old, (past, past))
    assert td.prune_weather_cache(tmp_path) == 1
    assert not old.exists() and new.exists()


S = bt.Scores


@pytest.mark.parametrize("challenger,champion,profile,suspect,promote", [
    (S(5.0, 9.0, 300, 300), S(6.0, 10.0, 300, 300), S(8.0, 9.5, 300, 300), False, True),
    # şampiyondan %1.3 iyi: yetmez
    (S(5.9, 9.9, 300, 300), S(6.0, 10.0, 300, 300), S(8.0, 12.0, 300, 300), False, False),
    # tam %2 iyi: yeter
    (S(5.88, 9.8, 300, 300), S(6.0, 10.0, 300, 300), S(8.0, 12.0, 300, 300), False, True),
    # 24 sa'te profilden kötü
    (S(4.0, 12.5, 300, 300), S(6.0, 14.0, 300, 300), S(8.0, 12.0, 300, 300), False, False),
    # takas şüphesi: her şeye rağmen terfi yok
    (S(1.0, 2.0, 300, 300), S(6.0, 10.0, 300, 300), S(8.0, 12.0, 300, 300), True, False),
    # şampiyon değerlendirilemedi: profilden iyiyse terfi
    (S(5.0, 9.0, 300, 300), None, S(8.0, 9.5, 300, 300), False, True),
    (S(float("nan"), float("nan"), 0, 0), None, S(8.0, 9.5, 300, 300), False, False),
])
def test_decide(challenger, champion, profile, suspect, promote):
    d = bt.decide(challenger, champion, profile, 0.02, suspect)
    assert d.promote is promote, d.reason


def test_profile_forecast_uses_target_hour():
    idx = pd.date_range("2026-11-01", periods=24 * 20, freq="h", tz="UTC")
    local_hour = idx.tz_convert("Europe/Istanbul").hour
    y = pd.Series(50.0 + local_hour, index=idx, dtype=float)
    cal = td.Calendar.of(idx)
    w = bt.backtest_window(y, idx[24 * 10], idx[24 * 18])
    s = bt.score(bt.profile_forecast(td.fit_state(y), cal, w), w)
    assert s.mae1 == pytest.approx(0.0) and s.mae24 == pytest.approx(0.0)
    assert s.n1 == w.size - 1 and s.n24 == w.size - 24   # hedefi pencere dışında kalanlar sayılmaz


def test_seasonal_table_missing_keys_fall_back_to_global_mean():
    fe = td.fit_state(pd.Series([10.0, 30.0], index=pd.DatetimeIndex(
        ["2026-11-02 05:00", "2026-11-02 06:00"], tz="UTC")))
    table = td.seasonal_table(fe)
    assert table[8, 0] == 10.0 and table[9, 0] == 30.0    # yerel 08/09, Pazartesi
    assert table[0, 3] == pytest.approx(20.0)
    assert td.HOUR == pd.Timedelta(timedelta(hours=1))
