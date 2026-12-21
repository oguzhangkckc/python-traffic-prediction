"""Faz 5/5b: eğitim verisi örnek kuralı, tam gün kuralı, backtest'in canlıyla eşdeğerliği (model ve profil),
en iyi tahminci kuralı."""

from __future__ import annotations

import os
import time
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from src.data.preprocessors.holiday_calendar import is_holiday
from src.models.profile_model import ProfileTrafficModel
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


class ReadTimeoutError(Exception):
    pass


def test_retrying_weather_fetch_backs_off_then_tries_once_after_exhaustion():
    calls, sleeps = [], []
    outcomes = [ReadTimeoutError("t1"), ReadTimeoutError("t2"), ReadTimeoutError("t3"),
                ReadTimeoutError("t4"), "ok", ReadTimeoutError("t5"), "ok2"]

    def fetch(*args):
        calls.append(args)
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    retrying = td.RetryingWeatherFetch(fetch, sleep=sleeps.append)
    with pytest.raises(ReadTimeoutError, match="t3"):
        retrying(41.0, 29.0, "2026-04-26", "2026-12-19", None)
    assert len(calls) == 3 and sleeps == list(td.WEATHER_RETRY_DELAYS)
    with pytest.raises(ReadTimeoutError, match="t4"):                 # aynı turda arşiv kapalı: tek deneme
        retrying(41.1, 29.1, "2026-04-26", "2026-12-19", None)
    assert len(calls) == 4 and len(sleeps) == 2
    assert retrying(41.2, 29.2, "a", "b", None) == "ok"               # başarı sayacı sıfırlar
    assert retrying(41.3, 29.3, "a", "b", None) == "ok2" and len(sleeps) == 3


def _cache_csv(path, start, days, rain):
    local = pd.date_range(start, periods=24 * days, freq="h")
    pd.DataFrame({"datetime_hour": local.strftime("%Y-%m-%d %H:%M:%S"), "RAIN_MM": rain,
                  "SNOWFALL_CM": 0.0}).to_csv(path, index=False, encoding="utf-8-sig")


def test_weather_frame_falls_back_to_nearest_cache_then_weather_data(tmp_path):
    def down(*args):
        raise ReadTimeoutError("HTTPSConnectionPool(host='archive-api.open-meteo.com') Read timed out")

    # aynı koordinatın geçen haftaki dosyası (yerel 11-01..11-02), başka lokasyonun daha yeni dosyası
    _cache_csv(tmp_path / "weather_41.0100_28.9900_2026-11-01_2026-11-02.csv", "2026-11-01", 2, 2.0)
    _cache_csv(tmp_path / "weather_40.9000_29.2000_2026-11-01_2026-11-03.csv", "2026-11-01", 3, 9.0)
    db_index = pd.date_range("2026-11-02 21:00", periods=6, freq="h", tz="UTC")        # yerel 11-03 00..05
    db = pd.DataFrame({"RAIN_MM": 0.5, "SNOWFALL_CM": 0.1}, index=db_index)
    grid = pd.date_range("2026-10-31 21:00", periods=24 * 4, freq="h", tz="UTC")         # yerel 11-01..11-04

    notes: list[str] = []
    frame, missing = td.weather_frame(41.01, 28.99, grid, date(2026, 11, 4), tmp_path, fetch=down,
                                      fallback_db=db, notes=notes)
    assert frame.loc[pd.Timestamp("2026-11-01 09:00", tz="UTC"), "RAIN_MM"] == 2.0      # önbellekten
    assert frame.loc[pd.Timestamp("2026-11-02 23:00", tz="UTC"), "RAIN_MM"] == 0.5      # weather_data'dan
    assert frame.loc[pd.Timestamp("2026-11-02 23:00", tz="UTC"), "SNOWFALL_CM"] == pytest.approx(0.1)
    assert missing == 18                                  # yerel 11-03 06..23; 11-04 bugün, sayılmaz
    assert not frame.isna().any().any()
    assert len(notes) == 1 and notes[0].startswith("hava eksik: Open-Meteo arşivi yanıt vermedi (ReadTimeoutError)")
    assert "önbellek weather_41.0100_28.9900_2026-11-01_2026-11-02.csv + weather_data 6 saat" in notes[0]
    assert "18 saat yine eksik" in notes[0]

    with pytest.raises(ReadTimeoutError):                 # notes yoksa (train_model CLI) eski davranış
        td.weather_frame(41.01, 28.99, grid, date(2026, 11, 4), tmp_path, fetch=down)


def test_weather_fallback_without_any_source_counts_all_archived_hours(tmp_path):
    def down(*args):
        raise TimeoutError("timed out")

    grid = pd.date_range("2026-10-31 21:00", periods=48, freq="h", tz="UTC")
    notes: list[str] = []
    frame, missing = td.weather_frame(41.01, 28.99, grid, date(2026, 11, 5), tmp_path / "yok", fetch=down,
                                      notes=notes)
    assert missing == 48 and (frame == 0.0).all().all()
    assert "yedek kaynak yok" in notes[0]


def test_prune_weather_cache(tmp_path):
    old, new = tmp_path / "weather_1.csv", tmp_path / "weather_2.csv"
    old.write_text("x")
    new.write_text("x")
    past = time.time() - 30 * 86400
    os.utime(old, (past, past))
    assert td.prune_weather_cache(tmp_path) == 1
    assert not old.exists() and new.exists()


def test_full_days_only_drops_local_days_under_twenty_hours():
    idx = pd.date_range("2026-11-01 21:00", periods=24 * 3, freq="h", tz="UTC")   # yerel 00:00'dan 3 gün
    s = pd.Series(50.0, index=idx).drop(idx[24:29])                                 # ikinci gün 19 saat
    s = pd.concat([s, pd.Series(40.0, index=pd.date_range("2026-11-10 09:00", periods=3, freq="h", tz="UTC"))])
    out = td.full_days_only(s)
    assert out.notna().sum() == 48 and out[idx[29:48]].isna().all()
    assert out["2026-11-10"].isna().all()                                           # kurtarılmış 3 saatlik gün
    grid = td.hourly_grid(s.index.min(), s.index.max() + td.HOUR)
    assert td.full_days_only(s.reindex(grid)).notna().sum() == 48                 # ızgarada da aynı
    s20 = pd.Series(50.0, index=idx[:24]).drop(idx[:4])
    assert td.full_days_only(s20).notna().sum() == 20


S = bt.Scores


def _s(score: float) -> bt.Scores:
    return S(score, score, 300, 300)


NAN = S(float("nan"), float("nan"), 0, 0)


@pytest.mark.parametrize("champion,challenger,profile,kwargs,winner,why", [
    # Pi 2026-12-18, CAGLAYAN_DONUS: profil challenger'dan yalnız %1.4 iyi; yine de kötü şampiyonu geçer
    (_s(11.33), _s(8.72), _s(8.60), {}, bt.PROFILE, "profil şampiyondan %24.1 iyi"),
    (_s(7.77), _s(3.645), _s(3.765), {}, bt.CHALLENGER, "profilden %3.2 iyi"),
    (_s(10.0), _s(9.9), _s(12.0), {}, None, "challenger (9.90 (9.90/9.90)) şampiyondan yeterince iyi değil"),
    (_s(10.0), _s(12.0), _s(9.9), {}, None, "profil (9.90 (9.90/9.90)) şampiyondan yeterince iyi değil"),
    (_s(9.0), _s(7.0), _s(7.07), {}, bt.PROFILE, "profilden yalnız %1.0 iyi < %2 → profil"),
    (_s(8.0), _s(7.0), _s(7.1), {}, bt.PROFILE, "profilden yalnız %1.4 iyi"),
    (_s(8.0), _s(7.0), _s(7.5), {}, bt.CHALLENGER, "challenger şampiyondan %12.5 iyi"),
    (_s(8.0), _s(7.5), _s(7.0), {}, bt.PROFILE, "profil şampiyondan"),
    # tam %2: yeter (challenger–profil ve yeni aday–şampiyon)
    (S(6.0, 10.0, 300, 300), S(5.88, 9.8, 300, 300), _s(12.0), {}, bt.CHALLENGER, "şampiyondan %2.0 iyi"),
    (_s(20.0), S(5.88, 9.8, 300, 300), S(6.0, 10.0, 300, 300), {}, bt.CHALLENGER, "profilden %2.0 iyi"),
    (_s(7.0), _s(7.0), _s(9.0), {}, None, "şampiyon en iyi"),                      # eşitlikte şampiyon
    (_s(6.0), _s(7.0), _s(9.0), {}, None, "şampiyon en iyi"),
    (_s(9.0), _s(1.0), _s(2.0), {"swap_suspect": True}, None, "takas"),
    (_s(9.0), _s(1.0), _s(2.0), {"leak_free": False}, None, "sızıntısız"),
    (None, _s(7.0), _s(7.1), {}, bt.PROFILE, "şampiyon ölçülemedi; profil alınır"),
    (NAN, _s(7.0), _s(9.0), {}, bt.CHALLENGER, "şampiyon ölçülemedi; challenger alınır"),
    (None, None, _s(7.0), {}, bt.PROFILE, "şampiyon ölçülemedi"),
    (_s(8.0), None, _s(7.0), {}, bt.PROFILE, "tek ölçülebilir yeni aday"),
    (_s(8.0), _s(7.0), NAN, {}, bt.CHALLENGER, "tek ölçülebilir yeni aday"),
    (_s(8.0), NAN, None, {}, None, "ölçülebilir yeni aday yok"),
    (NAN, NAN, NAN, {}, None, "ölçülebilir hedef yok"),
])
def test_decide_best(champion, challenger, profile, kwargs, winner, why):
    d = bt.decide_best({bt.CHAMPION: champion, bt.CHALLENGER: challenger, bt.PROFILE: profile}, 0.02, **kwargs)
    assert d.winner == winner and d.promote is (winner is not None), d.reason
    assert why in d.reason


def _weekly(start: str, days: int) -> pd.Series:
    """Yerel saat × gün deseni: profilin öğreneceği tablo belli."""
    idx = pd.date_range(start, periods=days * 24, freq="h", tz="UTC")
    local = idx.tz_convert("Europe/Istanbul")
    return pd.Series(40.0 + local.hour + 3.0 * local.dayofweek, index=idx)


def test_profile_model_table_treats_holidays_as_sunday():
    y = _weekly("2026-10-05 21:00", 28)                     # yerel 2026-10-06 → 11-02, 29 Ekim tatil
    holiday_day = y.index.tz_convert("Europe/Istanbul").date == date(2026, 10, 29)
    y[holiday_day] = 10.0
    cal = td.Calendar.of(y.index)
    model = ProfileTrafficModel("v")
    model.train(cal.features, y, holdout=0)
    table = model.table
    assert table[8, 3] == pytest.approx(40 + 8 + 9)         # Perşembe: tatil günü Perşembe ortalamasına girmez
    sundays = 4
    assert table[8, 6] == pytest.approx((sundays * (40 + 8 + 18) + 10.0) / (sundays + 1))
    hol = cal.features[holiday_day]
    assert model.predict(hol.iloc[[8]]) == [pytest.approx(table[8, 6])]


def test_profile_model_live_path_equals_backtest_and_roundtrips(tmp_path):
    measured = _weekly("2026-10-01", 36)
    measured = measured + np.random.default_rng(5).normal(0, 3, len(measured))
    grid = td.hourly_grid(measured.index.min(), pd.Timestamp("2026-11-05", tz="UTC") + bt.STEPS * td.HOUR)
    y = measured.reindex(grid)
    cal = td.Calendar.of(grid)
    train = (grid < pd.Timestamp("2026-10-24", tz="UTC")) & y.notna().to_numpy()
    model = ProfileTrafficModel("2026.12.27.0200")
    model.train(cal.features[train], y[train], holdout=0)
    fe = td.fit_state(y[train])
    weather = pd.DataFrame({"RAIN_MM": 2.0, "SNOWFALL_CM": 0.0}, index=grid)
    window = bt.backtest_window(y, pd.Timestamp("2026-10-25", tz="UTC"), pd.Timestamp("2026-11-05", tz="UTC"))
    fast = bt.recursive_forecast(model, fe, y, weather, cal, window)
    starts = grid[window.positions]
    for i in (0, window.size // 2, starts.get_loc(pd.Timestamp("2026-10-28 20:00", tz="UTC"))):
        slow = _live_forecast(model, fe, measured, weather, starts[i])
        np.testing.assert_allclose(fast[i], slow, rtol=0, atol=1e-9)
    # hedef saatin (yerel saat, etkin gün) hücresi; 29 Ekim (tatil) adımları Pazar
    i = starts.get_loc(pd.Timestamp("2026-10-28 20:00", tz="UTC"))       # yerel 28 Ekim 23:00
    assert fast[i, 1] == pytest.approx(model.table[0, 6]) and fast[i, 10] == pytest.approx(model.table[9, 6])

    model.info = {"train_from": "2026-10-01T00:00:00+00:00", "train_to": "2026-10-24T00:00:00+00:00"}
    model.save(str(tmp_path / "p.profile.joblib"))
    loaded = ProfileTrafficModel("2026.12.27.0200")
    loaded.load(str(tmp_path / "p.profile.joblib"))
    np.testing.assert_array_equal(loaded.table, model.table)
    assert loaded.info == model.info and loaded.name == "profile" and loaded.get_metrics() == {}


def test_window_subset_keeps_actuals_aligned():
    idx = pd.date_range("2026-11-01", periods=400, freq="h", tz="UTC")
    y = pd.Series(np.arange(400, dtype=float), index=idx)
    w = bt.backtest_window(y, idx[190], idx[300])
    keep = idx[w.positions] >= idx[250]
    sub = w.subset(keep)
    assert sub.size == 50 and idx[sub.positions[0]] == idx[250]
    assert sub.actual[1][0] == 251 and np.isnan(sub.actual[24][-1])


def test_seasonal_table_missing_keys_fall_back_to_global_mean():
    fe = td.fit_state(pd.Series([10.0, 30.0], index=pd.DatetimeIndex(
        ["2026-11-02 05:00", "2026-11-02 06:00"], tz="UTC")))
    table = td.seasonal_table(fe)
    assert table[8, 0] == 10.0 and table[9, 0] == 30.0    # yerel 08/09, Pazartesi
    assert table[0, 3] == pytest.approx(20.0)
    assert td.HOUR == pd.Timedelta(timedelta(hours=1))
