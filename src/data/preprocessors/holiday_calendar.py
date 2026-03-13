"""
Turk tatil takvimi — CSV dosyasindan tatil gunlerini yukler.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pandas as pd

_HOLIDAY_CSV = Path(__file__).resolve().parents[3] / "datasets_for_preprocessing" / "tr_holidays_official_and_religious.csv"
_holidays: set[date] | None = None


def _load_holidays() -> set[date]:
    """Tatil gunlerini CSV'den yukle ve cache'le."""
    global _holidays
    if _holidays is not None:
        return _holidays

    if _HOLIDAY_CSV.exists():
        df = pd.read_csv(_HOLIDAY_CSV, encoding="utf-8-sig")
        _holidays = set(pd.to_datetime(df["date"]).dt.date)
    else:
        _holidays = set()

    return _holidays


def is_holiday(dt: datetime | date) -> bool:
    """Verilen tarihin tatil gunu olup olmadigini dondurur."""
    holidays = _load_holidays()
    d = dt.date() if isinstance(dt, datetime) else dt
    return d in holidays
