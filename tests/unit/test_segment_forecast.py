"""src/segment_forecast birim testleri (DB / ağ gerektirmez)."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.segment_forecast.calendar import calendar_arrays
from src.segment_forecast.features import FeatureContext, SegmentStatics, feature_names
from src.segment_forecast.graph import SegmentGeometry, build_graph
from src.segment_forecast.ingest import ingest_local
from src.segment_forecast.profile import (
    build_profile_bank,
    compute_profile,
    fit_class_thresholds,
    ratio_to_class,
)
from src.segment_forecast.store import BinStore, Panel, load_panel

BM = 15
PER_DAY = 96


# ── takvim ──────────────────────────────────────────────────────────────────

def test_calendar_local_slots_and_holidays():
    times = pd.DatetimeIndex(["2026-10-27T21:00Z", "2026-10-28T12:00Z", "2026-10-29T06:00Z", "2026-10-31T09:15Z"])
    cal = calendar_arrays(times, BM)
    assert cal["slot"][0] == 0                       # 21:00 UTC = 00:00 yerel
    assert cal["half_day"][1] == 1                   # 28 Ekim arife (yarım gün)
    assert cal["holiday"][2] == 1 and cal["dow"][2] == 6 and cal["daytype"][2] == 2  # 29 Ekim
    assert cal["dow_raw"][2] == 3                    # gerçekte perşembe
    assert cal["daytype"][3] == 1                    # cumartesi
    assert cal["slot"][3] == (12 * 60 + 15) // 15    # 09:15 UTC = 12:15 yerel


# ── ingest ──────────────────────────────────────────────────────────────────

def _write_raw(root, hour_ts: pd.Timestamp, rows: list[tuple]):
    p = (root / "segment_traffic" / f"year={hour_ts.year}" / f"month={hour_ts.month:02d}"
         / f"day={hour_ts.day:02d}" / f"hour={hour_ts.hour:02d}"
         / f"segment_traffic_{hour_ts.strftime('%Y-%m-%d_%H')}.parquet")
    p.parent.mkdir(parents=True, exist_ok=True)
    coll, sid, spd, cc = zip(*rows, strict=True)
    t = pa.table({
        "collected_at": pa.array(pd.DatetimeIndex(coll).tz_convert("UTC"), type=pa.timestamp("us", tz="UTC")),
        "segment_id": pa.array(sid, pa.int32()),
        "data_date": pa.array([None] * len(rows), pa.timestamp("us", tz="UTC")),
        "speed_kmh": pa.array(spd, pa.float32()),
        "congestion_class": pa.array(cc, pa.int16()),
        "data_type": pa.array(["R"] * len(rows)),
        "data_time": pa.array(["00:00"] * len(rows)),
    })
    pq.write_table(t, p)


def test_ingest_median_and_filters(tmp_path):
    h = pd.Timestamp("2026-11-05T13:00Z")
    rows = [
        ("2026-11-05T13:01Z", 7, 40.0, 1),
        ("2026-11-05T13:05Z", 7, 50.0, 1),
        ("2026-11-05T13:09Z", 7, 10.0, 3),
        ("2026-11-05T13:12Z", 7, 0.0, 4),     # geçersiz hız → atılır
        ("2026-11-05T13:16Z", 7, 30.0, 2),    # sonraki bin
        ("2026-11-05T13:02Z", 9, 20.0, 3),
    ]
    _write_raw(tmp_path / "arch", h, rows)
    store = BinStore(tmp_path / "bins")
    stats = ingest_local(tmp_path / "arch", store, date(2026, 11, 5), date(2026, 11, 5), BM)
    assert stats["days_written"] == 1
    df = pq.read_table(store.day_path(date(2026, 11, 5))).to_pandas().sort_values(["segment_id", "bin_start"])
    r = df.iloc[0]
    assert r.segment_id == 7 and r.bin_start == pd.Timestamp("2026-11-05T13:00Z")
    assert r.speed_kmh == pytest.approx(40.0)  # medyan(40, 50, 10)
    assert r.congestion_class == 1 and r.n_obs == 3

    assert df.iloc[1].bin_start == pd.Timestamp("2026-11-05T13:15Z")
    assert set(df.segment_id) == {7, 9}


def test_aggregate_files_with_pi_limits_matches_default(tmp_path):
    from src.segment_forecast.ingest import aggregate_files, day_files

    h = pd.Timestamp("2026-11-05T13:00Z")
    _write_raw(tmp_path / "arch", h, [
        ("2026-11-05T13:01Z", 7, 40.0, 1), ("2026-11-05T13:05Z", 7, 50.0, 2),
        ("2026-11-05T13:16Z", 7, 30.0, 2), ("2026-11-05T13:02Z", 9, 20.0, None),
    ])
    files = day_files(tmp_path / "arch", date(2026, 11, 5))
    spill = tmp_path / "spill"
    limited = aggregate_files(files, BM, threads=2, memory_limit="64MB", spill_dir=spill)
    assert limited.equals(aggregate_files(files, BM))
    assert spill.is_dir()


def _write_raw_day(root, day: date, segments: int = 150, per_hour: int = 12, seed: int = 0) -> None:
    rng = np.random.default_rng(seed)
    n = segments * per_hour
    for hour in range(24):
        h = pd.Timestamp(day.isoformat(), tz="UTC") + pd.Timedelta(hours=hour)
        coll = (h + pd.to_timedelta(rng.integers(0, 3600, n), unit="s")).tolist()
        sid = np.repeat(np.arange(1, segments + 1), per_hour).tolist()
        spd = rng.uniform(-5.0, 190.0, n).round(1).tolist()  # bir kısmı geçerli aralığın dışında
        cc = [None if c == 0 else int(c) for c in rng.integers(0, 5, n)]
        _write_raw(root, h, list(zip(coll, sid, spd, cc, strict=True)))


def test_aggregate_files_by_hour_matches_single_query_under_small_memory_limit(tmp_path, monkeypatch):
    """Pi'de tam gün tek sorguda DuckDB OOM veriyordu: her saat ayrı sorgu, sonuç tek sorguyla aynı."""
    from src.segment_forecast import ingest

    day = date(2026, 12, 20)
    _write_raw_day(tmp_path / "arch", day)
    files = ingest.day_files(tmp_path / "arch", day)
    assert len(files) == 24

    con = ingest._connect(None, None, None)
    try:
        single = ingest._aggregate(con, files, BM * 60)
    finally:
        con.close()

    queried: list[list] = []
    real = ingest._aggregate
    monkeypatch.setattr(ingest, "_aggregate", lambda c, fs, bin_s: queried.append(list(fs)) or real(c, fs, bin_s))
    by_hour = ingest.aggregate_files(files, BM, threads=2, memory_limit="64MB", spill_dir=tmp_path / "spill")

    assert queried == [[f] for f in files]
    assert by_hour.schema == single.schema and by_hour.num_rows == single.num_rows > 24 * 4 * 100
    a, b = by_hour.to_pandas(), single.to_pandas()
    for col in ("bin_start", "segment_id", "speed_kmh", "congestion_class", "n_obs"):
        assert a[col].equals(b[col]), col
    np.testing.assert_allclose(a["speed_mean"], b["speed_mean"], rtol=1e-6)


def test_aggregate_files_falls_back_to_single_query_when_hour_files_overlap(tmp_path, caplog):
    import logging

    from src.segment_forecast import ingest

    h = pd.Timestamp("2026-11-05T13:00Z")
    _write_raw(tmp_path / "arch", h, [("2026-11-05T13:01Z", 7, 40.0, 1), ("2026-11-05T13:05Z", 7, 50.0, 1)])
    # 13:xx satırı hour=14 dizinine düşmüş: saat başına toplama aynı bin'i iki kez üretirdi
    _write_raw(tmp_path / "arch", h + pd.Timedelta(hours=1), [("2026-11-05T13:09Z", 7, 10.0, 3)])
    files = ingest.day_files(tmp_path / "arch", date(2026, 11, 5))

    with caplog.at_level(logging.WARNING, logger="src.segment_forecast.ingest"):
        df = ingest.aggregate_files(files, BM).to_pandas()

    assert len(df) == 1
    assert df.speed_kmh[0] == pytest.approx(40.0) and df.n_obs[0] == 3  # medyan(40, 50, 10)
    assert "çakışıyor" in caplog.text


def test_duckdb_connection_caps_threads_and_spills_to_dir(tmp_path):
    from src.segment_forecast import ingest

    con = ingest._connect(8, "64MB", tmp_path / "spill")
    try:
        threads, order, temp = con.execute(
            "SELECT current_setting('threads'), current_setting('preserve_insertion_order'), "
            "current_setting('temp_directory')"
        ).fetchone()
    finally:
        con.close()
    assert (int(threads), order, temp) == (2, False, str(tmp_path / "spill"))
    assert ingest._duckdb_threads(None) == 2 and ingest._duckdb_threads(1) == 1


# ── profil / eşikler ────────────────────────────────────────────────────────

def test_class_thresholds_recovered():
    rng = np.random.default_rng(0)
    S, T = 30, 3000
    true_thr = np.clip(np.array([0.7, 0.5, 0.3]) + rng.normal(0, 0.04, (S, 1)), 0.1, 0.9)
    ratio = rng.uniform(0.05, 1.1, (S, T)).astype(np.float32)
    cc = (1 + (ratio < true_thr[:, :1]) + (ratio < true_thr[:, 1:2]) + (ratio < true_thr[:, 2:3])).astype(np.int8)
    thr = fit_class_thresholds(ratio, cc)
    assert np.abs(thr - true_thr).max() < 0.02
    cls = ratio_to_class(ratio[:, 0], thr)
    assert (cls == cc[:, 0]).mean() > 0.95


def test_profile_fallback_for_empty_segment():
    times = pd.date_range("2026-10-04T21:00Z", periods=14 * PER_DAY, freq="15min")
    cal = calendar_arrays(times, BM)
    S = 3
    ratio = np.full((S, len(times)), np.nan, np.float32)
    ratio[0] = 0.9
    ratio[1] = 0.5
    prof = compute_profile(ratio, cal["local_day"], cal["slot"], cal["dow"], np.arange(len(times)), PER_DAY)
    assert np.allclose(prof.dow[0], 0.9, atol=1e-5)
    assert np.isfinite(prof.dow[2]).all()     # verisi olmayan segment global profile düşer
    assert np.allclose(prof.dow[2], 0.7, atol=1e-5)


# ── graf ────────────────────────────────────────────────────────────────────

def test_graph_downstream_chain():
    seg = np.array([1, 2, 3])
    pts = np.array([[41.0, 29.0], [41.0, 29.004], [41.0, 29.008], [41.0, 29.012]])
    geom = SegmentGeometry(
        seg_ids=seg, start=pts[:3], end=pts[1:], mid=(pts[:3] + pts[1:]) / 2,
        length_m=np.full(3, 336.0, np.float32), district=["A", "A", "B"],
    )
    g = build_graph(seg, geom)
    assert g.down[0, 1] == 1.0 and g.down[1, 2] == 1.0 and g.down[2].nnz == 0
    assert g.up[1, 0] == 1.0 and g.down2[0, 2] == 1.0


# ── sızıntı testi ───────────────────────────────────────────────────────────

def _random_panel(S=12, days=22, seed=1):
    rng = np.random.default_rng(seed)
    T = days * PER_DAY
    t0 = pd.Timestamp("2026-10-04T21:00Z")
    slot = np.arange(T) % PER_DAY
    base = 50 - 25 * np.exp(-0.5 * ((slot - 34) / 6) ** 2)
    speed = (base[None, :] * rng.uniform(0.8, 1.2, (S, 1)) + rng.normal(0, 3, (S, T))).astype(np.float32)
    speed[rng.random((S, T)) < 0.05] = np.nan
    cc = np.where(speed < 30, 3, 1).astype(np.int8)
    return Panel(np.arange(100, 100 + S, dtype=np.int64), t0, BM, speed, cc)


def _ctx(panel: Panel, k_max: int):
    from src.segment_forecast.profile import to_ratio

    T_ext = panel.T + k_max
    cal = calendar_arrays(panel.times(extra=k_max), BM)
    ff = np.full(panel.S, 55.0, np.float32)
    R = to_ratio(panel.speed, ff)
    bank = build_profile_bank(R, cal, panel.T, T_ext, PER_DAY, 56, 7, 7)
    st = SegmentStatics(ff, np.full(panel.S, 0.8, np.float32), np.full(panel.S, 0.1, np.float32),
                        np.full(panel.S, 300, np.float32), np.ones(panel.S, np.int16),
                        np.tile(np.array([0.7, 0.5, 0.3], np.float32), (panel.S, 1)))
    seg = panel.seg_ids
    pts = np.column_stack([np.full(panel.S + 1, 41.0), 29 + 0.004 * np.arange(panel.S + 1)])
    geom = SegmentGeometry(seg, pts[:-1], pts[1:], (pts[:-1] + pts[1:]) / 2,
                           np.full(panel.S, 300, np.float32), ["A"] * panel.S)
    return FeatureContext(R, panel.cc, cal, bank, st, build_graph(seg, geom), BM)


@pytest.mark.parametrize("k", [1, 4, 24, 96])
def test_features_use_only_past_data(k):
    panel = _random_panel()
    o = 17 * PER_DAY + 30
    names = feature_names(False)
    ctx_a = _ctx(panel, 96)
    si = np.arange(panel.S)
    oi = np.full(panel.S, o)
    Xa = ctx_a.matrix(si, oi, k, names)

    future = panel.speed.copy()
    rng = np.random.default_rng(5)
    future[:, o + 1:] = rng.uniform(1, 120, future[:, o + 1:].shape)
    cc2 = panel.cc.copy()
    cc2[:, o + 1:] = 4
    ctx_b = _ctx(Panel(panel.seg_ids, panel.t0, BM, future, cc2), 96)
    Xb = ctx_b.matrix(si, oi, k, names)
    np.testing.assert_allclose(Xa, Xb, equal_nan=True, err_msg="özellikler gelecek veriye bağlı (sızıntı)")
    # ama hedef değişmeli
    assert not np.allclose(ctx_a.R[:, o + k], ctx_b.R[:, o + k], equal_nan=True)


# ── uçtan uca (küçük) ───────────────────────────────────────────────────────

def test_train_and_forecast_roundtrip(tmp_path):
    from src.segment_forecast.inference import SegmentForecaster
    from src.segment_forecast.ingest import ingest_local
    from src.segment_forecast.model import TrainConfig, train
    from src.segment_forecast.synthetic import generate_archive

    generate_archive(tmp_path / "arch", date(2026, 10, 5), 26, n_segments=40, snapshot_minutes=5, seed=3)
    store = BinStore(tmp_path / "bins")
    ingest_local(tmp_path / "arch", store, date(2026, 10, 4), date(2026, 10, 30), BM)
    cfg = TrainConfig(horizons_min=[15, 60], test_days=3, val_days=3, max_train_rows=40_000,
                      learning_rate=0.2, num_leaves=15, max_rounds=60, early_stopping=10, refit=True)
    art, metrics = train(store, tmp_path / "models", cfg, str(tmp_path / "arch" / "segment_geometry.json"),
                         start=pd.Timestamp("2026-10-04T21:00Z"), end=pd.Timestamp("2026-10-30T21:00Z"),
                         version="t1")
    assert set(metrics) == {"15", "60"}
    assert metrics["15"]["model"]["mae_kmh"] < metrics["15"]["profile"]["mae_kmh"] * 1.05
    fc = SegmentForecaster.load(tmp_path / "models")
    assert fc.version == "t1"
    end = pd.Timestamp("2026-10-30T12:00Z")
    start = end - pd.Timedelta(minutes=BM * fc.history_bins_needed())
    panel = load_panel(store, start, end, BM, seg_ids=fc.seg_ids)
    res = fc.predict(panel)
    assert res.origin_bin_start == pd.Timestamp("2026-10-30T11:45Z")
    assert res.target_bin_start(60) == pd.Timestamp("2026-10-30T12:45Z")
    for h in (15, 60):
        assert res.speed_kmh[h].shape == (len(fc.seg_ids),)
        assert np.isfinite(res.speed_kmh[h]).all()
        assert set(np.unique(res.congestion_class[h])) <= {1, 2, 3, 4}


def test_partial_day_summary_is_one_line():
    from src.segment_forecast.model import summarize_partial_days

    partial = {date(2026, 8, 24): 0, date(2026, 9, 1): 3, date(2026, 10, 2): 13, date(2026, 11, 14): 0}
    assert summarize_partial_days(partial) == "4 gün dışarıda: 2026-08-24 → 2026-11-14; verisiz 2 gün, 3–13 saatli 2 gün"
    assert summarize_partial_days({date(2026, 9, 1): 7}) == "1 gün dışarıda: 2026-09-01 → 2026-09-01; 7 saatli 1 gün"
    assert summarize_partial_days({date(2026, 9, 1): 0}) == "1 gün dışarıda: 2026-09-01 → 2026-09-01; verisiz 1 gün"
