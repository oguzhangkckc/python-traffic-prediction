"""holiday_calendar: paket tabanlı takvim, istisna cache'i, eski CSV/eğitim anlamıyla uyum."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from src.data.preprocessors import holiday_calendar as hc
from src.scripts.preprocess_locations import build_holiday_dates
from src.segment_forecast import calendar as seg_cal

LEGACY_CSV = Path(__file__).resolve().parents[2] / "datasets_for_preprocessing" / "tr_holidays_official_and_religious.csv"


@pytest.fixture(autouse=True)
def _no_overrides():
    hc.set_overrides({})
    yield
    hc.set_overrides({})


def d(s: str) -> date:
    return date.fromisoformat(s)


@pytest.mark.parametrize("day", [
    "2026-03-20", "2026-03-21", "2026-03-22",
    "2026-05-27", "2026-05-28", "2026-05-29", "2026-05-30",
    "2026-10-29", "2027-01-01",
])
def test_2026_official_holidays(day):
    assert hc.is_official_holiday(d(day))
    assert hc.is_holiday(d(day))
    assert not hc.is_half_day(d(day))


@pytest.mark.parametrize("day, in_tatil", [("2026-03-19", True), ("2026-05-26", True), ("2026-10-28", False)])
def test_2026_arifes_are_half_days(day, in_tatil):
    assert hc.is_half_day(d(day))
    assert not hc.is_official_holiday(d(day))
    # TATİL özelliği yalnız dini arifeleri içerir (eski CSV ve eğitim verisi böyle)
    assert hc.is_holiday(d(day)) is in_tatil


def test_ordinary_day():
    info = hc.day_info(d("2026-12-16"))
    assert not (info.is_official_holiday or info.is_half_day or info.is_holiday or info.is_ramadan)
    assert info.name is None and info.override is None


@pytest.mark.parametrize("year", [2028, 2035])
def test_future_bayram_lists_not_empty(year):
    bayrams = hc.religious_holidays(year)
    assert bayrams[hc.RAMAZAN_BAYRAMI] and bayrams[hc.KURBAN_BAYRAMI]
    assert hc.calendar_source(year) == "package"
    for days in bayrams.values():
        assert all(hc.is_official_holiday(x) for x in days)
        assert hc.is_half_day(min(days) - timedelta(days=1))


def test_same_bayram_twice_in_one_year_gets_two_arifes():
    kurban = hc.religious_holidays(2039)[hc.KURBAN_BAYRAMI]
    assert d("2039-01-05") in kurban and d("2039-12-26") in kurban
    assert hc.is_half_day(d("2039-01-04")) and hc.is_half_day(d("2039-12-25"))


def test_ramadan_window():
    assert hc.is_ramadan(d("2026-02-20"))
    assert hc.is_ramadan(d("2026-03-19"))       # arife Ramazan'ın son günü
    assert not hc.is_ramadan(d("2026-03-20"))   # bayramın ilk günü
    assert not hc.is_ramadan(d("2026-01-15"))
    assert sum(hc.is_ramadan(d("2026-02-01") + timedelta(days=i)) for i in range(60)) == hc.RAMADAN_DAYS


def test_tz_aware_utc_uses_istanbul_date():
    late_utc = datetime(2026, 10, 28, 22, 30, tzinfo=timezone.utc)  # 29 Ekim 01:30 İstanbul
    assert hc.is_holiday(late_utc)
    assert hc.day_info(late_utc).date == d("2026-10-29")
    assert not hc.is_holiday(datetime(2026, 10, 28, 22, 30))         # naive → yerel kabul
    assert hc.is_holiday(pd.Timestamp("2026-10-28T22:30Z"))


def test_override_precedence():
    hc.set_overrides({
        d("2026-12-31"): hc.OVERRIDE_HOLIDAY,    # köprü izni
        d("2026-10-29"): hc.OVERRIDE_WORKDAY,    # paket tatil diyor
        d("2026-07-14"): hc.OVERRIDE_HALF_DAY,   # sıradan güne yarım gün
        d("2026-05-27"): hc.OVERRIDE_HALF_DAY,   # bayram gününü yarım güne çevir
    })
    assert hc.is_official_holiday(d("2026-12-31")) and hc.is_holiday(d("2026-12-31"))
    assert not hc.is_official_holiday(d("2026-10-29")) and not hc.is_holiday(d("2026-10-29"))
    assert hc.is_half_day(d("2026-07-14")) and not hc.is_holiday(d("2026-07-14"))
    assert hc.is_half_day(d("2026-05-27")) and not hc.is_official_holiday(d("2026-05-27"))
    assert hc.day_info(d("2026-10-29")).override == "workday"
    assert hc.day_info(d("2026-10-29")).name == "Cumhuriyet Bayramı"
    hc.set_overrides({})
    assert hc.is_holiday(d("2026-10-29")) and not hc.is_holiday(d("2026-12-31"))


def test_invalid_override_kind_rejected_and_cache_kept():
    hc.set_overrides({d("2026-12-31"): hc.OVERRIDE_HOLIDAY})
    with pytest.raises(ValueError):
        hc.set_overrides({d("2026-12-30"): "bridge"})
    assert hc.current_overrides() == {d("2026-12-31"): "holiday"}


class _FakeSession:
    def __init__(self, rows):
        self._rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt):
        return SimpleNamespace(scalars=lambda: iter(self._rows))


async def test_refresh_fills_cache_from_db_rows():
    rows = [SimpleNamespace(date=d("2026-12-31"), kind="holiday"), SimpleNamespace(date=d("2026-10-29"), kind="workday")]
    version = hc.overrides_version()
    assert await hc.refresh_calendar_overrides(lambda: _FakeSession(rows)) == 2
    assert hc.current_overrides() == {d("2026-12-31"): "holiday", d("2026-10-29"): "workday"}
    assert hc.overrides_version() > version
    assert hc.is_holiday(d("2026-12-31"))


async def test_refresh_failure_keeps_previous_cache():
    hc.set_overrides({d("2026-12-31"): hc.OVERRIDE_HOLIDAY})

    def broken():
        raise ConnectionError("db down")

    with pytest.raises(ConnectionError):
        await hc.refresh_calendar_overrides(broken)
    assert hc.is_holiday(d("2026-12-31"))


@pytest.fixture
def no_package(monkeypatch):
    monkeypatch.setattr(hc, "_holidays_module", lambda: None)
    hc._year_table.cache_clear()
    yield
    hc._year_table.cache_clear()


def test_fallback_without_package(no_package):
    assert not hc.package_available()
    assert hc.is_holiday(d("2026-10-29"))
    assert hc.is_half_day(d("2026-03-19")) and hc.is_holiday(d("2026-03-19"))
    assert hc.is_half_day(d("2026-10-28")) and not hc.is_holiday(d("2026-10-28"))
    assert hc.calendar_source(2026) == "fallback"
    assert hc.calendar_source(2030) == "none"
    assert not hc.is_holiday(d("2030-01-01"))


def test_fallback_matches_package_for_embedded_years():
    for y in (2025, 2026, 2027):
        fallback = hc._fallback_window(y)
        assert fallback is not None
        assert {x for x in fallback[0] if x.year == y} == set(hc._year_table(y).public)


# ── Eski anlamla uyum (reviewer notu 3) ──────────────────────────────────────

def test_matches_legacy_2025_csv_for_every_day():
    if not LEGACY_CSV.exists():
        pytest.fail(f"Test fixture'ı eksik: {LEGACY_CSV}")
    legacy = set(pd.to_datetime(pd.read_csv(LEGACY_CSV, encoding="utf-8-sig")["date"]).dt.date)
    days = pd.date_range("2025-01-01", "2025-12-31", freq="D").date
    assert len(days) == 365
    mismatches = [x for x in days if hc.is_holiday(x) != (x in legacy)]
    assert mismatches == []


def test_matches_previous_training_tatil_algorithm():
    import holidays

    previous = set()
    # Adlar yerel dile göre gelir (LANG=C.UTF-8 → İngilizce); eğitim Türkçe adları arıyordu, dili sabitle
    for x, name in holidays.Turkey(years=range(2015, 2041), language="tr").items():
        previous.add(pd.Timestamp(x))
        if "Ramazan Bayramı" in name or "Kurban Bayramı" in name:
            previous.add(pd.Timestamp(x - timedelta(days=1)))
    previous = {x for x in previous if 2015 <= x.year <= 2040}
    assert build_holiday_dates(2015, 2040) == previous


def test_half_days_match_package_half_day_category():
    import holidays

    for y in range(2024, 2041):
        assert set(holidays.Turkey(years=y, categories=("half_day",))) == set(hc._year_table(y).half_day), y


# ── segment_forecast.calendar istisnaları görür ──────────────────────────────

def test_segment_calendar_follows_overrides():
    times = pd.DatetimeIndex(["2026-06-10T09:00Z", "2026-10-29T09:00Z"])
    hc.set_overrides({d("2026-06-10"): hc.OVERRIDE_HOLIDAY, d("2026-10-29"): hc.OVERRIDE_WORKDAY})
    cal = seg_cal.calendar_arrays(times, 15)
    assert list(cal["holiday"]) == [1, 0]
    assert d("2026-06-10") in seg_cal.holiday_dates() and d("2026-10-29") not in seg_cal.holiday_dates()
    hc.set_overrides({})
    cal = seg_cal.calendar_arrays(times, 15)
    assert list(cal["holiday"]) == [0, 1]
    assert d("2026-06-10") not in seg_cal.holiday_dates() and d("2026-10-29") in seg_cal.holiday_dates()
    assert d("2026-10-28") in seg_cal.half_day_dates()
