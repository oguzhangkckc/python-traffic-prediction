"""TrafficFeatureEngineer: takvim özellikleri İstanbul yerel saatinden; tz'siz zaman yerel sayılır."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from src.data.preprocessors.feature_engineer import TrafficFeatureEngineer, local_time

UTC = timezone.utc


def _engineer() -> TrafficFeatureEngineer:
    fe = TrafficFeatureEngineer()
    fe.seasonal_mean = {(h, d): 40.0 + h + 0.1 * d for h in range(24) for d in range(7)}
    fe.global_mean = 55.0
    return fe


def _history(index: pd.DatetimeIndex) -> pd.Series:
    return pd.Series(np.linspace(30, 80, len(index)), index=index)


def test_local_time_conversion():
    assert local_time(datetime(2026, 12, 16, 5, tzinfo=UTC)) == pd.Timestamp("2026-12-16 08:00")
    assert local_time(datetime(2026, 12, 16, 8)) == pd.Timestamp("2026-12-16 08:00")
    assert local_time(pd.Timestamp("2026-12-31 22:30", tz="UTC")) == pd.Timestamp("2027-01-01 01:30")


@pytest.mark.parametrize("utc_ts", [
    datetime(2026, 12, 16, 5, tzinfo=UTC),     # sabah zirvesi 08:00 yerel
    datetime(2026, 12, 31, 21, tzinfo=UTC),    # yıl/ay/gün ve haftanın günü UTC'de farklı
    datetime(2027, 3, 1, 22, tzinfo=UTC),
])
def test_utc_aware_and_local_naive_give_same_row(utc_ts):
    fe = _engineer()
    utc_index = pd.date_range(utc_ts - timedelta(hours=200), utc_ts - timedelta(hours=1), freq="h")
    local_index = utc_index.tz_convert("Europe/Istanbul").tz_localize(None)
    gaps = [5, 30, 120]                         # bazı lag'ler seasonal_mean'e düşsün
    h_utc = _history(utc_index).drop(utc_index[gaps])
    h_local = _history(local_index).drop(local_index[gaps])

    row_utc = fe.make_prediction_row(utc_ts, h_utc, {"RAIN_MM": 1.5}, holiday=True)
    row_local = fe.make_prediction_row(local_time(utc_ts).to_pydatetime(), h_local, {"RAIN_MM": 1.5}, holiday=True)
    pd.testing.assert_frame_equal(row_utc, row_local)

    local = local_time(utc_ts)
    assert row_utc["hour_sin"].iloc[0] == pytest.approx(np.sin(2 * np.pi * local.hour / 24))
    assert row_utc["dow_sin"].iloc[0] == pytest.approx(np.sin(2 * np.pi * local.weekday() / 7))
    assert row_utc["day_sin"].iloc[0] == pytest.approx(np.sin(2 * np.pi * local.day / 31))


def test_seasonal_fallback_key_uses_local_hour():
    fe = _engineer()
    empty = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
    row = fe.make_prediction_row(datetime(2026, 12, 16, 5, tzinfo=UTC), empty)
    # lag_1 hedefi 04:00Z = 07:00 yerel, Çarşamba (2)
    assert row["GIDISHIZ_lag_1"].iloc[0] == pytest.approx(40.0 + 7 + 0.2)


def test_prepare_dataframe_same_for_utc_and_local_index():
    local_index = pd.date_range("2026-11-01 00:00", periods=24 * 10, freq="h")
    utc_index = local_index.tz_localize("Europe/Istanbul").tz_convert("UTC")
    values = 60 + 20 * np.sin(np.arange(len(local_index)) * 2 * np.pi / 24)
    base = {"GIDISHIZ": values, "RAIN_MM": 0.0, "SNOWFALL_CM": 0.0, "TATİL": 0}

    fe_local, fe_utc = TrafficFeatureEngineer(), TrafficFeatureEngineer()
    out_local = fe_local.prepare_dataframe(pd.DataFrame(base, index=local_index))
    out_utc = fe_utc.prepare_dataframe(pd.DataFrame(base, index=utc_index))

    assert fe_local.seasonal_mean == fe_utc.seasonal_mean
    cols = TrafficFeatureEngineer.FEATURE_COLS
    np.testing.assert_allclose(out_local[cols].to_numpy(), out_utc[cols].to_numpy())


def test_seed_csv_times_are_istanbul_local_regardless_of_process_tz(tmp_path):
    from src.scripts.seed_data import parse_csv

    csv = tmp_path / "loc.csv"
    csv.write_text(
        "TARİH,ZAMAN,GIDISHIZ,GIDENARACSAYISI,RAIN_MM,SNOWFALL_CM,TATİL\n"
        "2025-03-10,08:00:00,42,100,0,0,0\n",
        encoding="utf-8",
    )
    ts = parse_csv(str(csv))["datetime"].iloc[0]
    assert ts.tzinfo is not None
    assert ts.tz_convert("UTC") == pd.Timestamp("2025-03-10 05:00", tz="UTC")
