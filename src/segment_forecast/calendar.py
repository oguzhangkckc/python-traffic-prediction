"""
Takvim yardımcıları: yerel saat dilimi, gün tipi, resmi/dini tatiller.

İstanbul 2016'dan beri sabit UTC+3 (yaz saati yok). Yine de zoneinfo kullanıyoruz.

Tatiller her yıl için OTOMATİK hesaplanır (`holidays` paketi; dini bayramlar Hicri
takvimden). Arife günleri bayramların ilk gününden bir önceki gün olarak türetilir.
Paket yoksa 2025-2027 için gömülü liste kullanılır. Ek tatil / köprü günleri için
SEGFC_EXTRA_HOLIDAYS="2026-12-31,2027-01-02" gibi bir liste verilebilir.
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from functools import lru_cache

import numpy as np
import pandas as pd

LOCAL_TZ = "Europe/Istanbul"

# Diyanet / Resmi Gazete tarihleri (holidays==0.111 paketi ile çapraz kontrol edildi)
_OFFICIAL_HOLIDAYS: dict[int, list[str]] = {
    2025: [
        "2025-01-01", "2025-03-30", "2025-03-31", "2025-04-01", "2025-04-23",
        "2025-05-01", "2025-05-19", "2025-06-06", "2025-06-07", "2025-06-08",
        "2025-06-09", "2025-07-15", "2025-08-30", "2025-10-29",
    ],
    2026: [
        "2026-01-01", "2026-03-20", "2026-03-21", "2026-03-22", "2026-04-23",
        "2026-05-01", "2026-05-19", "2026-05-27", "2026-05-28", "2026-05-29",
        "2026-05-30", "2026-07-15", "2026-08-30", "2026-10-29",
    ],
    2027: [
        "2027-01-01", "2027-03-09", "2027-03-10", "2027-03-11", "2027-04-23",
        "2027-05-01", "2027-05-16", "2027-05-17", "2027-05-18", "2027-05-19",
        "2027-07-15", "2027-08-30", "2027-10-29",
    ],
}

# Yarım gün tatiller (arife + 28 Ekim öğleden sonra)
_HALF_DAYS: dict[int, list[str]] = {
    2025: ["2025-03-29", "2025-06-05", "2025-10-28"],
    2026: ["2026-03-19", "2026-05-26", "2026-10-28"],
    2027: ["2027-03-08", "2027-05-15", "2027-10-28"],
}


def _auto_holidays() -> tuple[set[date], set[date]] | None:
    """holidays paketiyle (2024 → bu yıl+2) resmi tatiller ve arifeler."""
    try:
        import holidays as _hol
    except ImportError:
        return None
    this_year = date.today().year
    years = range(2024, this_year + 3)
    tr = _hol.Turkey(years=years)
    full = set(tr.keys())
    half: set[date] = set()
    for y in years:
        half.add(date(y, 10, 28))  # 29 Ekim arifesi (yarım gün)
        for name in ("Ramazan Bayramı", "Kurban Bayramı"):
            firsts = sorted(d for d, n in tr.items() if d.year == y and name in n)
            if firsts:
                half.add(firsts[0] - timedelta(days=1))
    return full, half


@lru_cache(maxsize=1)
def _holiday_sets() -> tuple[frozenset[date], frozenset[date]]:
    full = {date.fromisoformat(d) for ds in _OFFICIAL_HOLIDAYS.values() for d in ds}
    half = {date.fromisoformat(d) for ds in _HALF_DAYS.values() for d in ds}
    auto = _auto_holidays()
    if auto is not None:
        full |= auto[0]
        half |= auto[1]
    return frozenset(full), frozenset(half - full)


@lru_cache(maxsize=1)
def holiday_dates() -> frozenset[date]:
    days = set(_holiday_sets()[0])
    extra = os.getenv("SEGFC_EXTRA_HOLIDAYS", "")
    for token in extra.split(","):
        token = token.strip()
        if token:
            days.add(date.fromisoformat(token))
    return frozenset(days)


@lru_cache(maxsize=1)
def half_day_dates() -> frozenset[date]:
    return _holiday_sets()[1]


def covered_years() -> set[int]:
    return {d.year for d in holiday_dates()}


# Gün tipi: 0=hafta içi, 1=cumartesi, 2=pazar/resmi tatil
DAYTYPE_WEEKDAY, DAYTYPE_SATURDAY, DAYTYPE_SUNDAY = 0, 1, 2
N_DAYTYPES = 3


def calendar_arrays(bin_starts_utc: pd.DatetimeIndex, bin_minutes: int) -> dict[str, np.ndarray]:
    """Her bin başlangıcı için yerel takvim özellikleri.

    Döner (hepsi uzunluk T):
        slot      : günün kaçıncı bin'i (yerel), 0..(1440/bin_minutes - 1)
        dow       : 0=Pzt..6=Paz; resmi tatiller 6 (pazar) olarak işaretlenir (profil için)
        dow_raw   : tatil düzeltmesi olmadan gerçek gün
        daytype   : 0 hafta içi / 1 cumartesi / 2 pazar+tatil
        holiday   : 1/0
        half_day  : 1/0 (arife vb.)
        local_day : yerel gün numarası (1970-01-01'den itibaren gün sayısı)
    """
    if bin_starts_utc.tz is None:
        bin_starts_utc = bin_starts_utc.tz_localize("UTC")
    local = bin_starts_utc.tz_convert(LOCAL_TZ)
    minutes = local.hour.to_numpy() * 60 + local.minute.to_numpy()
    slot = (minutes // bin_minutes).astype(np.int16)
    dow_raw = local.dayofweek.to_numpy().astype(np.int8)

    local_dates = local.date
    hol_set = holiday_dates()
    half_set = half_day_dates()
    holiday = np.fromiter((d in hol_set for d in local_dates), dtype=np.int8, count=len(local_dates))
    half_day = np.fromiter((d in half_set for d in local_dates), dtype=np.int8, count=len(local_dates))

    dow = np.where(holiday == 1, 6, dow_raw).astype(np.int8)
    daytype = np.where(dow == 6, DAYTYPE_SUNDAY, np.where(dow == 5, DAYTYPE_SATURDAY, DAYTYPE_WEEKDAY)).astype(np.int8)

    naive_local = local.tz_localize(None)
    local_day = ((naive_local - pd.Timestamp("1970-01-01")) // pd.Timedelta(days=1)).to_numpy().astype(np.int32)

    return {
        "slot": slot,
        "dow": dow,
        "dow_raw": dow_raw,
        "daytype": daytype,
        "holiday": holiday,
        "half_day": half_day,
        "local_day": local_day,
    }


def daytype_of_dow(dow: int) -> int:
    if dow == 6:
        return DAYTYPE_SUNDAY
    if dow == 5:
        return DAYTYPE_SATURDAY
    return DAYTYPE_WEEKDAY


def local_day_bounds_utc(day: date) -> tuple[pd.Timestamp, pd.Timestamp]:
    start = pd.Timestamp(day).tz_localize(LOCAL_TZ).tz_convert("UTC")
    end = pd.Timestamp(day + timedelta(days=1)).tz_localize(LOCAL_TZ).tz_convert("UTC")
    return start, end
