"""
Takvim yardımcıları: yerel saat dilimi, gün tipi, resmi/dini tatiller.

İstanbul 2016'dan beri sabit UTC+3 (yaz saati yok). Yine de zoneinfo kullanıyoruz.

Tatil bilgisinin tek kaynağı src/data/preprocessors/holiday_calendar.py (holidays paketi +
calendar_overrides istisnaları). Burada segment modelinin anlamı korunur:
  holiday  = resmi tatil (istisnalar dahil)
  half_day = arife ve 28 Ekim (tam gün tatil olanlar hariç)
  dow = 6  = resmi tatil ∪ Ramazan/Kurban arifesi (holiday_calendar.is_holiday, 28 Ekim hariç):
             profil ve gün tipi bu günleri Pazar sayar (lokasyon profiliyle aynı kural, Faz 5b)
Ek tatil / köprü günleri için SEGFC_EXTRA_HOLIDAYS="2026-12-31,2027-01-02" gibi bir liste
verilebilir (admin panelindeki takvim istisnaları tercih edilmeli).
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from functools import lru_cache

import numpy as np
import pandas as pd

from src.data.preprocessors import holiday_calendar as hc

LOCAL_TZ = "Europe/Istanbul"
_FIRST_YEAR = 2024


def _extra_holidays(raw: str) -> frozenset[date]:
    return frozenset(date.fromisoformat(t.strip()) for t in raw.split(",") if t.strip())


def _day_flags(d: date, extra: frozenset[date]) -> tuple[bool, bool]:
    holiday = d in extra or hc.is_official_holiday(d)
    return holiday, (not holiday) and hc.is_half_day(d)


def _sunday_like(d: date, extra: frozenset[date]) -> bool:
    return d in extra or hc.is_holiday(d)


def _year_range() -> range:
    return range(_FIRST_YEAR, date.today().year + 3)


@lru_cache(maxsize=4)
def _sets(overrides_version: int, extra_raw: str, years: range) -> tuple[frozenset[date], frozenset[date]]:
    extra = _extra_holidays(extra_raw)
    hol: set[date] = set(extra)
    half: set[date] = set()
    for y in years:
        d, end = date(y, 1, 1), date(y, 12, 31)
        while d <= end:
            is_hol, is_half = _day_flags(d, extra)
            if is_hol:
                hol.add(d)
            elif is_half:
                half.add(d)
            d += timedelta(days=1)
    return frozenset(hol), frozenset(half)


def _current_sets() -> tuple[frozenset[date], frozenset[date]]:
    return _sets(hc.overrides_version(), os.getenv("SEGFC_EXTRA_HOLIDAYS", ""), _year_range())


def holiday_dates() -> frozenset[date]:
    return _current_sets()[0]


def half_day_dates() -> frozenset[date]:
    return _current_sets()[1]


def covered_years() -> set[int]:
    return {d.year for d in holiday_dates()}


# Gün tipi: 0=hafta içi, 1=cumartesi, 2=pazar/resmi tatil
DAYTYPE_WEEKDAY, DAYTYPE_SATURDAY, DAYTYPE_SUNDAY = 0, 1, 2
N_DAYTYPES = 3


def calendar_arrays(bin_starts_utc: pd.DatetimeIndex, bin_minutes: int) -> dict[str, np.ndarray]:
    """Her bin başlangıcı için yerel takvim özellikleri.

    Döner (hepsi uzunluk T):
        slot      : günün kaçıncı bin'i (yerel), 0..(1440/bin_minutes - 1)
        dow       : 0=Pzt..6=Paz; resmi tatil ve dini arife 6 (pazar) olarak işaretlenir (profil için)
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
    extra = _extra_holidays(os.getenv("SEGFC_EXTRA_HOLIDAYS", ""))
    flags = {d: (*_day_flags(d, extra), _sunday_like(d, extra)) for d in set(local_dates)}
    holiday = np.fromiter((flags[d][0] for d in local_dates), dtype=np.int8, count=len(local_dates))
    half_day = np.fromiter((flags[d][1] for d in local_dates), dtype=np.int8, count=len(local_dates))
    sunday = np.fromiter((flags[d][2] for d in local_dates), dtype=bool, count=len(local_dates))

    dow = np.where(sunday, 6, dow_raw).astype(np.int8)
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
