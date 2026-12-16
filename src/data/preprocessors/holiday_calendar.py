"""
Türkiye takvimi — sistemdeki tek tatil kaynağı.

Resmi tatiller `holidays` paketinden yıl yıl, ilk ihtiyaçta hesaplanır (dini bayramlar
Hicri takvimden; ileri yıllar paket tarafından tahmini işaretlenir). Paket yüklenemezse
2025-2027 için gömülü liste kullanılır.

Anlamlar:
  is_official_holiday(d) : resmi tatil (tam gün)
  is_half_day(d)         : arife — Ramazan/Kurban Bayramı'nın ilk gününden önceki gün — ve 28 Ekim
  is_ramadan(d)          : Ramazan Bayramı'nın ilk gününden önceki 30 gün (±1 gün)
  is_holiday(d)          : modellerin TATİL özelliği = resmi tatil ∪ Ramazan/Kurban arifesi.
                           28 Ekim dahil DEĞİL: eğitim verisi (preprocess_locations) ve eski
                           2025 CSV'si böyleydi; anlam değişirse modellerin yeniden eğitilmesi gerekir.

`calendar_overrides` tablosundaki elle girilmiş istisnalar pakete göre önceliklidir.
Bu modüldeki fonksiyonlar senkron koddan (feature engineering) çağrıldığı için DB'ye
gitmez: istisnalar process içi cache'te durur, cache'i async `refresh_calendar_overrides()`
doldurur. Cache hiç dolmadıysa takvim istisnasız çalışır.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from types import ModuleType
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

LOCAL_TZ = ZoneInfo("Europe/Istanbul")

OVERRIDE_HOLIDAY, OVERRIDE_HALF_DAY, OVERRIDE_WORKDAY = "holiday", "half_day", "workday"
OVERRIDE_KINDS = (OVERRIDE_HOLIDAY, OVERRIDE_HALF_DAY, OVERRIDE_WORKDAY)

RAMADAN_DAYS = 30
RAMAZAN_BAYRAMI, KURBAN_BAYRAMI = "Ramazan Bayramı", "Kurban Bayramı"

# Diyanet / Resmi Gazete tarihleri (holidays==0.111 ile çapraz kontrol edildi)
_FALLBACK_PUBLIC: dict[int, tuple[str, ...]] = {
    2025: (
        "2025-01-01", "2025-03-30", "2025-03-31", "2025-04-01", "2025-04-23",
        "2025-05-01", "2025-05-19", "2025-06-06", "2025-06-07", "2025-06-08",
        "2025-06-09", "2025-07-15", "2025-08-30", "2025-10-29",
    ),
    2026: (
        "2026-01-01", "2026-03-20", "2026-03-21", "2026-03-22", "2026-04-23",
        "2026-05-01", "2026-05-19", "2026-05-27", "2026-05-28", "2026-05-29",
        "2026-05-30", "2026-07-15", "2026-08-30", "2026-10-29",
    ),
    2027: (
        "2027-01-01", "2027-03-09", "2027-03-10", "2027-03-11", "2027-04-23",
        "2027-05-01", "2027-05-16", "2027-05-17", "2027-05-18", "2027-05-19",
        "2027-07-15", "2027-08-30", "2027-10-29",
    ),
}
# (ilk gün, gün sayısı)
_FALLBACK_BAYRAMS: dict[int, dict[str, tuple[str, int]]] = {
    2025: {RAMAZAN_BAYRAMI: ("2025-03-30", 3), KURBAN_BAYRAMI: ("2025-06-06", 4)},
    2026: {RAMAZAN_BAYRAMI: ("2026-03-20", 3), KURBAN_BAYRAMI: ("2026-05-27", 4)},
    2027: {RAMAZAN_BAYRAMI: ("2027-03-09", 3), KURBAN_BAYRAMI: ("2027-05-16", 4)},
}


@dataclass(frozen=True)
class _YearTable:
    public: frozenset[date]
    names: Mapping[date, str]
    religious_arife: frozenset[date]
    half_day: frozenset[date]
    ramadan: frozenset[date]
    bayram_days: Mapping[str, tuple[date, ...]]
    source: str  # "package" | "fallback" | "none"


@dataclass(frozen=True)
class DayInfo:
    date: date
    is_official_holiday: bool
    is_half_day: bool
    is_ramadan: bool
    is_holiday: bool
    name: str | None
    override: str | None


@lru_cache(maxsize=1)
def _holidays_module() -> ModuleType | None:
    try:
        import holidays
    except ImportError:
        logger.warning("holidays paketi yüklenemedi; takvim gömülü 2025-2027 listesine düşüyor")
        return None
    return holidays


def package_available() -> bool:
    return _holidays_module() is not None


def _runs(days: set[date]) -> list[tuple[date, ...]]:
    """Ardışık günleri bloklara ayırır — aynı bayram bir yılda iki kez olabiliyor (ör. 2039)."""
    runs: list[list[date]] = []
    for d in sorted(days):
        if runs and d - runs[-1][-1] == timedelta(days=1):
            runs[-1].append(d)
        else:
            runs.append([d])
    return [tuple(r) for r in runs]


_Window = tuple[dict[date, str], dict[str, set[date]]]


def _package_window(year: int) -> _Window | None:
    """year-1..year+1: yıl sınırını aşan bayram ve 1 Ocak bayramının arifesi doğru çıksın."""
    mod = _holidays_module()
    if mod is None:
        return None
    try:
        tr = mod.Turkey(years=range(year - 1, year + 2), language="tr")
    except Exception:
        logger.exception("holidays paketi %d için tatil üretemedi", year)
        return None
    names = {d: str(n) for d, n in tr.items()}
    bayrams = {b: {d for d, n in names.items() if b in n} for b in (RAMAZAN_BAYRAMI, KURBAN_BAYRAMI)}
    return names, bayrams


def _fallback_window(year: int) -> _Window | None:
    if year not in _FALLBACK_PUBLIC:
        return None
    years = [y for y in (year - 1, year, year + 1) if y in _FALLBACK_PUBLIC]
    names = {date.fromisoformat(d): "Resmi tatil" for y in years for d in _FALLBACK_PUBLIC[y]}
    bayrams: dict[str, set[date]] = {RAMAZAN_BAYRAMI: set(), KURBAN_BAYRAMI: set()}
    for y in years:
        for b, (first, length) in _FALLBACK_BAYRAMS[y].items():
            start = date.fromisoformat(first)
            for i in range(length):
                d = start + timedelta(days=i)
                bayrams[b].add(d)
                names[d] = b
    return names, bayrams


@lru_cache(maxsize=64)
def _year_table(year: int) -> _YearTable:
    source = "package"
    window = _package_window(year)
    if window is None:
        source, window = "fallback", _fallback_window(year)
    if window is None:
        logger.warning("%d yılı için tatil bilgisi yok; bu yıl tatilsiz hesaplanıyor", year)
        oct28 = frozenset({date(year, 10, 28)})
        return _YearTable(frozenset(), {}, frozenset(), oct28, frozenset(), {}, "none")

    names, bayrams = window
    arife: set[date] = set()
    ramadan: set[date] = set()
    for b, days in bayrams.items():
        for run in _runs(days):
            arife.add(run[0] - timedelta(days=1))
            if b == RAMAZAN_BAYRAMI:
                ramadan.update(run[0] - timedelta(days=i) for i in range(1, RAMADAN_DAYS + 1))

    def in_year(ds: set[date]) -> frozenset[date]:
        return frozenset(d for d in ds if d.year == year)

    religious_arife = in_year(arife)
    return _YearTable(
        public=in_year(set(names)),
        names={d: n for d, n in names.items() if d.year == year},
        religious_arife=religious_arife,
        half_day=religious_arife | {date(year, 10, 28)},
        ramadan=in_year(ramadan),
        bayram_days={b: tuple(sorted(in_year(days))) for b, days in bayrams.items()},
        source=source,
    )


def to_local_date(value: datetime | date) -> date:
    """tz-aware datetime → İstanbul yerel tarihi; naive datetime zaten yerel kabul edilir."""
    if isinstance(value, datetime):
        if value.tzinfo is not None and value.utcoffset() is not None:
            return value.astimezone(LOCAL_TZ).date()
        return value.date()
    return value


# ── İstisna (override) cache'i ────────────────────────────────────────────────

_overrides: dict[date, str] = {}
_overrides_version = 0


def set_overrides(mapping: Mapping[date, str]) -> None:
    global _overrides, _overrides_version
    bad = {d: k for d, k in mapping.items() if k not in OVERRIDE_KINDS}
    if bad:
        raise ValueError(f"Geçersiz takvim istisnası türü: {bad}")
    _overrides = dict(mapping)
    _overrides_version += 1


def current_overrides() -> dict[date, str]:
    return dict(_overrides)


def overrides_version() -> int:
    return _overrides_version


async def refresh_calendar_overrides(session_factory: Callable[[], Any] | None = None) -> int:
    """calendar_overrides tablosunu okuyup cache'i yeniler; yüklenen istisna sayısını döner.

    Hata olursa önceki cache korunur ve istisna yukarı fırlatılır (çağıran karar versin).
    """
    from src.data.repositories.calendar_override_repository import CalendarOverrideRepository

    if session_factory is None:
        from src.infrastructure.database.connection import AsyncSessionLocal
        session_factory = AsyncSessionLocal
    async with session_factory() as session:
        rows = await CalendarOverrideRepository(session).list_all()
    set_overrides({row.date: row.kind for row in rows})
    logger.info("Takvim istisnaları yenilendi: %d kayıt", len(rows))
    return len(rows)


# ── Sorgu fonksiyonları (saf; DB'ye gitmez) ──────────────────────────────────

def is_official_holiday(value: datetime | date) -> bool:
    d = to_local_date(value)
    kind = _overrides.get(d)
    if kind is not None:
        return kind == OVERRIDE_HOLIDAY
    return d in _year_table(d.year).public


def is_half_day(value: datetime | date) -> bool:
    d = to_local_date(value)
    kind = _overrides.get(d)
    if kind is not None:
        return kind == OVERRIDE_HALF_DAY
    table = _year_table(d.year)
    return d in table.half_day and d not in table.public


def is_ramadan(value: datetime | date) -> bool:
    d = to_local_date(value)
    return d in _year_table(d.year).ramadan


def is_holiday(value: datetime | date) -> bool:
    """Modellerin TATİL özelliği: resmi tatil ∪ Ramazan/Kurban arifesi (28 Ekim hariç).

    half_day istisnası yalnız dini arifede TATİL=1 bırakır; başka bir güne girilen yarım
    gün istisnası, 28 Ekim gibi, TATİL'i değiştirmez.
    """
    d = to_local_date(value)
    if is_official_holiday(d):
        return True
    return is_half_day(d) and d in _year_table(d.year).religious_arife


def package_day_name(value: datetime | date) -> str | None:
    """İstisnalar hesaba katılmadan paketin o gün için verdiği ad."""
    d = to_local_date(value)
    table = _year_table(d.year)
    name = table.names.get(d)
    if name is None and d in table.half_day:
        name = "28 Ekim (yarım gün)" if (d.month, d.day) == (10, 28) else "Arife (yarım gün)"
    return name


def day_info(value: datetime | date) -> DayInfo:
    d = to_local_date(value)
    return DayInfo(
        date=d,
        is_official_holiday=is_official_holiday(d),
        is_half_day=is_half_day(d),
        is_ramadan=is_ramadan(d),
        is_holiday=is_holiday(d),
        name=package_day_name(d),
        override=_overrides.get(d),
    )


def religious_holidays(year: int) -> dict[str, tuple[date, ...]]:
    """{"Ramazan Bayramı": (...), "Kurban Bayramı": (...)} — yalnız o yıla düşen günler."""
    return dict(_year_table(year).bayram_days)


def calendar_source(year: int) -> str:
    return _year_table(year).source
