"""
Arşiv formatında gerçekçi SENTETİK segment verisi üretir (yalnızca test/deneme için).

Üretilen veri gerçek arşivle aynı düzen ve şemadadır:
    <out>/segment_traffic/year=YYYY/month=MM/day=DD/hour=HH/segment_traffic_YYYY-MM-DD_HH.parquet
    <out>/segment_geometry.json   ([{segment_id, coordinates: [[lat, lon], ...], district}])

Modellenen yapılar: koridorlar (ardışık segmentler, iki yön), sabah/akşam zirveleri,
darboğazdan geriye (upstream) yayılan kuyruk, hafta sonu / tatil etkisi, günlük rastgele
yoğunluk çarpanı, yağmur, kaza/olay kaynaklı geriye yayılan sıkışmalar, ölçüm gürültüsü,
toplayıcı kesintileri ve seyrek veri veren segmentler.

Buradaki doğruluk sonuçları gerçek İstanbul trafiğini TEMSİL ETMEZ; amaç pipeline'ı
uçtan uca, gerçek arşiv şemasıyla test etmektir.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from src.segment_forecast.calendar import calendar_arrays

logger = logging.getLogger(__name__)

DISTRICTS = [
    "Beşiktaş", "Şişli", "Kadıköy", "Üsküdar", "Bakırköy", "Fatih", "Ataşehir",
    "Maltepe", "Kartal", "Sarıyer", "Beyoğlu", "Esenler", "Bağcılar", "Ümraniye",
]

RAW_SCHEMA = pa.schema([
    pa.field("collected_at", pa.timestamp("us", tz="UTC")),
    pa.field("segment_id", pa.int32()),
    pa.field("data_date", pa.timestamp("us", tz="UTC")),
    pa.field("speed_kmh", pa.float32()),
    pa.field("congestion_class", pa.int16()),
    pa.field("data_type", pa.string()),
    pa.field("data_time", pa.string()),
])


@dataclass
class SegmentSpec:
    seg_ids: np.ndarray        # (S,)
    corridor: np.ndarray       # (S,) koridor no
    pos: np.ndarray            # (S,) koridordaki sıra (0 = en upstream)
    corr_len: np.ndarray       # (S,) koridor uzunluğu (segment)
    ff: np.ndarray             # (S,) serbest akış hızı
    am: np.ndarray             # (S,) sabah zirvesi şiddeti
    pm: np.ndarray             # (S,) akşam zirvesi şiddeti
    mid: np.ndarray            # (S,) öğle şiddeti
    thr: np.ndarray            # (S, 3) oran eşikleri (sınıf 1/2, 2/3, 3/4)
    sparse: np.ndarray         # (S,) seyrek veri olasılığı
    geometry: list[dict]


def _build_segments(n_segments: int, rng: np.random.Generator) -> SegmentSpec:
    seg_ids, corridor, pos, corr_len, ff, am, pm, mid, geometry = [], [], [], [], [], [], [], [], []
    next_id = 100
    c = 0
    while len(seg_ids) < n_segments:
        L = int(rng.integers(8, 26))
        road = rng.choice(["otoyol", "ana", "kent"], p=[0.3, 0.45, 0.25])
        base_ff = {"otoyol": 88.0, "ana": 58.0, "kent": 38.0}[road]
        district = str(rng.choice(DISTRICTS))
        # Koridor geometrisi: İstanbul kutusu içinde rastgele yön
        lat0, lon0 = rng.uniform(40.95, 41.12), rng.uniform(28.80, 29.20)
        ang = rng.uniform(0, 2 * np.pi)
        step = rng.uniform(0.003, 0.006)
        pts = [(lat0 + i * step * np.sin(ang) + rng.normal(0, 0.0003),
                lon0 + i * step * np.cos(ang) + rng.normal(0, 0.0003)) for i in range(L + 1)]
        # iki yön: A yönü sabah ağır, B yönü akşam ağır
        am_strength = rng.uniform(0.5, 0.95)
        pm_strength = rng.uniform(0.5, 0.95)
        bottleneck = int(rng.integers(L // 2, L))
        for direction in (0, 1):
            seq = pts if direction == 0 else pts[::-1]
            b = bottleneck if direction == 0 else L - 1 - bottleneck
            for i in range(L):
                # darboğaza yaklaştıkça (upstream tarafta) şiddet artar
                dist = b - i
                decay = max(np.exp(-max(dist, 0) / 12.0), 0.45) if dist >= 0 else max(np.exp(dist / 2.0), 0.3) * 0.6
                main = am_strength if direction == 0 else pm_strength
                other = (pm_strength if direction == 0 else am_strength) * 0.35
                seg_ids.append(next_id)
                corridor.append(c)
                pos.append(i)
                corr_len.append(L)
                ff.append(base_ff * rng.uniform(0.85, 1.15))
                am.append((main if direction == 0 else other) * decay)
                pm.append((other if direction == 0 else main) * decay)
                mid.append(rng.uniform(0.05, 0.2) * decay)
                geometry.append({
                    "segment_id": next_id,
                    "coordinates": [[round(seq[i][0], 6), round(seq[i][1], 6)],
                                    [round(seq[i + 1][0], 6), round(seq[i + 1][1], 6)]],
                    "district": district,
                })
                next_id += 1
            c += 1
    S = len(seg_ids)
    base_thr = np.array([0.70, 0.50, 0.30])
    thr = np.clip(base_thr[None, :] + rng.normal(0, 0.04, size=(S, 1)), 0.1, 0.9)
    sparse = np.where(rng.random(S) < 0.06, rng.uniform(0.2, 0.5, S), 0.01)
    return SegmentSpec(
        seg_ids=np.array(seg_ids), corridor=np.array(corridor), pos=np.array(pos),
        corr_len=np.array(corr_len), ff=np.array(ff, dtype=np.float32),
        am=np.array(am), pm=np.array(pm), mid=np.array(mid), thr=thr, sparse=sparse,
        geometry=geometry,
    )


def _peak(minute: np.ndarray, center: float, sd: float) -> np.ndarray:
    # düzleştirilmiş zirve: İstanbul'da zirveler uzun bir plato şeklinde
    return np.minimum(1.0, 1.6 * np.exp(-0.5 * ((minute - center) / sd) ** 2))


def generate_archive(
    out_dir: str | Path,
    start_day: date,
    n_days: int,
    n_segments: int = 500,
    snapshot_minutes: int = 2,
    seed: int = 7,
) -> SegmentSpec:
    rng = np.random.default_rng(seed)
    out = Path(out_dir)
    spec = _build_segments(n_segments, rng)
    S = len(spec.seg_ids)
    (out).mkdir(parents=True, exist_ok=True)
    (out / "segment_geometry.json").write_text(json.dumps(spec.geometry), encoding="utf-8")

    per_day = 1440 // snapshot_minutes
    n_corr = int(spec.corridor.max()) + 1
    noise_state = np.zeros(S)

    for d_i in range(n_days):
        day = start_day + timedelta(days=d_i)
        # Yerel gün snapshot zamanları (UTC)
        local_start = pd.Timestamp(day).tz_localize("Europe/Istanbul")
        times_local = local_start + pd.to_timedelta(np.arange(per_day) * snapshot_minutes, unit="min")
        times_utc = times_local.tz_convert("UTC")
        cal = calendar_arrays(pd.DatetimeIndex(times_utc[:1]), 15)
        dow, holiday, half = int(cal["dow_raw"][0]), int(cal["holiday"][0]), int(cal["half_day"][0])
        minute = np.arange(per_day) * snapshot_minutes  # yerel dakika

        if holiday or dow == 6:
            am_f, pm_f, mid_f = 0.12, 0.30, 0.35
        elif dow == 5:
            am_f, pm_f, mid_f = 0.25, 0.55, 0.9
        else:
            am_f = 1.05 if dow == 0 else 1.0
            pm_f = 1.15 if dow == 4 else 1.0
            mid_f = 1.0
        if half:
            pm_f *= 0.6
            mid_f *= 1.5
        day_mult = rng.lognormal(0, 0.15)
        # yağmur: günlerin ~%25'inde 1-6 saatlik epizotlar
        rain = np.zeros(per_day)
        if rng.random() < 0.25:
            for _ in range(int(rng.integers(1, 3))):
                st = int(rng.integers(0, per_day))
                ln = int(rng.integers(60, 360) // snapshot_minutes)
                rain[st:st + ln] = rng.uniform(0.5, 1.0)
        rain_mult = 1.0 + 0.7 * rain  # (per_day,)

        am_c = 8 * 60 + 15 + rng.normal(0, 10)
        pm_c = 18 * 60 + 15 + rng.normal(0, 12)
        base = (
            spec.am[:, None] * am_f * _peak(minute, am_c, 55)[None, :]
            + spec.pm[:, None] * pm_f * _peak(minute, pm_c, 75)[None, :]
            + spec.mid[:, None] * mid_f * _peak(minute, 13 * 60, 120)[None, :]
        ) * day_mult * rain_mult[None, :]

        # Olaylar: koridor başına günlük ~0.25; geriye doğru yayılan kuyruk
        incident = np.zeros((S, per_day))
        for c in range(n_corr):
            k = rng.poisson(0.25)
            if k == 0:
                continue
            idx = np.where(spec.corridor == c)[0]
            for _ in range(k):
                j = int(rng.integers(0, len(idx)))
                st = int(rng.integers(6 * 60, 22 * 60) // snapshot_minutes)
                dur = int(rng.integers(20, 120) // snapshot_minutes)
                sev = rng.uniform(0.3, 0.65)
                speed_up = rng.uniform(4, 10) / snapshot_minutes  # segment başına kaç snapshot gecikme
                for back in range(0, j + 1):
                    s = idx[j - back]
                    delay = int(back * speed_up)
                    s0 = st + delay
                    e0 = st + dur + int(back * speed_up * 0.5)
                    if s0 >= per_day or s0 >= e0:
                        continue
                    level = sev * np.exp(-back / 4.0)
                    if level < 0.05:
                        break
                    ramp = np.linspace(0.3, 1.0, max(1, min(e0, per_day) - s0))
                    incident[s, s0:min(e0, per_day)] = np.maximum(incident[s, s0:min(e0, per_day)], level * ramp)

        cong = np.clip(base + incident, 0, 0.93)
        ff_today = spec.ff[:, None] * (1 - 0.08 * rain[None, :])
        # AR(1) çarpımsal gürültü
        eps = rng.normal(0, 0.035, size=(S, per_day))
        noise = np.empty((S, per_day))
        for t in range(per_day):
            noise_state = 0.85 * noise_state + eps[:, t]
            noise[:, t] = noise_state
        ratio = np.clip((1 - cong) * (1 + noise), 0.04, 1.2)
        speed = (ff_today * ratio).astype(np.float32)
        true_ratio = speed / spec.ff[:, None]
        cls = np.ones((S, per_day), dtype=np.int16)
        for k in range(3):
            cls += (true_ratio < spec.thr[:, k:k + 1]).astype(np.int16)

        # Eksik veri: seyrek segmentler (blok halinde) + toplayıcı kesintisi (tam saatler)
        missing = np.zeros((S, per_day), dtype=bool)
        blocks = per_day // (30 // snapshot_minutes)
        blk = rng.random((S, blocks)) < spec.sparse[:, None]
        missing |= np.repeat(blk, 30 // snapshot_minutes, axis=1)[:, :per_day]
        hours_out = rng.random(24) < 0.006

        for h in range(24):
            if hours_out[h]:
                continue
            sl = slice(h * 60 // snapshot_minutes, (h + 1) * 60 // snapshot_minutes)
            hour_times = times_utc[sl]
            n_t = len(hour_times)
            m = ~missing[:, sl]
            s_idx, t_idx = np.nonzero(m)
            jitter = rng.integers(0, 20, size=n_t)
            coll = (hour_times + pd.to_timedelta(jitter, unit="s"))
            coll_arr = coll.to_numpy()[t_idx]
            data_date = hour_times.to_numpy()[t_idx]
            local_hhmm = times_local[sl].strftime("%H:%M").to_numpy()[t_idx]
            table = pa.table({
                "collected_at": pa.array(coll_arr, type=pa.timestamp("us", tz="UTC")),
                "segment_id": pa.array(spec.seg_ids[s_idx].astype(np.int32)),
                "data_date": pa.array(data_date, type=pa.timestamp("us", tz="UTC")),
                "speed_kmh": pa.array(speed[:, sl][s_idx, t_idx]),
                "congestion_class": pa.array(cls[:, sl][s_idx, t_idx]),
                "data_type": pa.array(np.full(len(s_idx), "R")),
                "data_time": pa.array(local_hhmm),
            }, schema=RAW_SCHEMA)
            hb = hour_times[0].floor("h")
            path = (out / "segment_traffic" / f"year={hb.year}" / f"month={hb.month:02d}"
                    / f"day={hb.day:02d}" / f"hour={hb.hour:02d}"
                    / f"segment_traffic_{hb.strftime('%Y-%m-%d_%H')}.parquet")
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                # yerel gün UTC'de iki güne yayıldığı için aynı UTC saati iki kez yazılamaz;
                # yine de güvenlik için birleştir
                table = pa.concat_tables([pq.read_table(path, schema=RAW_SCHEMA), table])
            pq.write_table(table, path, compression="snappy")
        logger.info("synthetic: %s üretildi", day)
    return spec
