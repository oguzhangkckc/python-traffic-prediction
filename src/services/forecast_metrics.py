"""Canlı tahmin doğruluğu (Faz 5.4): tahmin × gerçekleşen tkm_segment ölçümü → location_forecast_metrics.

Gün = hedef saatin yerel (Europe/Istanbul) günü. Her (lokasyon, hedef saat, ufuk) için en son üretilmiş,
degraded olmayan tahmin (confidence > DEGRADED_CONFIDENCE) alınır. Job son METRIC_DAYS günü her gün yeniden
yazar (geç gelen backfill ölçümleri de girer); PK (date, location_id, horizon_hours, model_version).
model_name tahmini üreten modelin adı (lightgbm | profile; Faz 5b, migration 0021).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text

from src.services.prediction_service import DEGRADED_CONFIDENCE

LOCAL = ZoneInfo("Europe/Istanbul")
HORIZONS = (1, 6, 24)
METRIC_DAYS = 7
RECENT_DAYS = 7
BASELINE_DAYS = 28
DEGRADE_RATIO = 1.25
MIN_RECENT_N = 72
MIN_BASELINE_N = 168
ALERT_KEY = "forecast_mae:{code}"

_UPSERT_SQL = text("""
    INSERT INTO location_forecast_metrics (date, location_id, horizon_hours, model_version, model_name, n, mae_kmh,
                                           computed_at)
    SELECT (p.target_time AT TIME ZONE 'Europe/Istanbul')::date, p.location_id, p.horizon_hours, p.model_version,
           max(p.model_name), count(*), avg(abs(p.predicted_speed - m.average_speed)), now()
    FROM (
        SELECT DISTINCT ON (location_id, target_time, horizon_hours)
               location_id, target_time, horizon_hours, predicted_speed, model_name,
               COALESCE(model_version, '?') AS model_version
        FROM predictions
        WHERE horizon_hours = ANY(:horizons) AND predicted_speed IS NOT NULL
          AND target_time >= :lo AND target_time < :hi AND created_at >= :created_lo
          AND (confidence IS NULL OR confidence > :degraded)
        ORDER BY location_id, target_time, horizon_hours, created_at DESC
    ) p
    JOIN traffic_measurements m
      ON m.location_id = p.location_id AND m.time = p.target_time AND m.source = 'tkm_segment'
         AND m.average_speed IS NOT NULL
    GROUP BY 1, 2, 3, 4
    ON CONFLICT (date, location_id, horizon_hours, model_version)
    DO UPDATE SET n = EXCLUDED.n, mae_kmh = EXCLUDED.mae_kmh, model_name = EXCLUDED.model_name,
                  computed_at = EXCLUDED.computed_at
""")

_STALE_SQL = text("""
    DELETE FROM location_forecast_metrics f
    WHERE f.date >= :d_lo AND f.date < :d_hi AND f.computed_at < :started
""")

# n ağırlıklı MAE: sürümler arası günlük satırlar birleşir
_WINDOW_SQL = text("""
    SELECT l.code, f.horizon_hours,
           sum(f.n) FILTER (WHERE f.date > :recent_lo) AS n_recent,
           sum(f.mae_kmh * f.n) FILTER (WHERE f.date > :recent_lo)
               / NULLIF(sum(f.n) FILTER (WHERE f.date > :recent_lo), 0) AS mae_recent,
           sum(f.n) FILTER (WHERE f.date <= :recent_lo) AS n_base,
           sum(f.mae_kmh * f.n) FILTER (WHERE f.date <= :recent_lo)
               / NULLIF(sum(f.n) FILTER (WHERE f.date <= :recent_lo), 0) AS mae_base
    FROM location_forecast_metrics f JOIN traffic_locations l ON l.id = f.location_id
    WHERE f.date > :base_lo AND f.date <= :day
    GROUP BY l.code, f.horizon_hours
""")

_DAY_SQL = text("""
    SELECT l.code, f.horizon_hours, sum(f.n) AS n, sum(f.mae_kmh * f.n) / NULLIF(sum(f.n), 0) AS mae,
           string_agg(DISTINCT f.model_version, ',') AS versions,
           string_agg(DISTINCT f.model_name, ',') AS kinds
    FROM location_forecast_metrics f JOIN traffic_locations l ON l.id = f.location_id
    WHERE f.date = :day
    GROUP BY l.code, f.horizon_hours
""")


def local_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=LOCAL)


def yesterday(now: datetime) -> date:
    return now.astimezone(LOCAL).date() - timedelta(days=1)


async def compute_metrics(session: Any, now: datetime, days: int = METRIC_DAYS) -> dict[str, Any]:
    """Son `days` tam yerel günü yeniden hesaplar (bugün hariç). Caller commit eder."""
    last = yesterday(now)
    first = last - timedelta(days=days - 1)
    lo, hi = local_midnight(first), local_midnight(last + timedelta(days=1))
    started = await session.scalar(text("SELECT now()"))
    result = await session.execute(_UPSERT_SQL, {
        "horizons": list(HORIZONS), "lo": lo, "hi": hi, "created_lo": lo - timedelta(hours=max(HORIZONS) + 1),
        "degraded": DEGRADED_CONFIDENCE,
    })
    # Sürüm etiketi değişen ya da artık eşleşmeyen eski satırlar kalmasın
    stale = await session.execute(_STALE_SQL, {"d_lo": first, "d_hi": last + timedelta(days=1),
                                               "started": started})
    return {"from": first.isoformat(), "to": last.isoformat(), "rows": result.rowcount,
            "removed": stale.rowcount}


@dataclass(frozen=True)
class Degradation:
    code: str
    horizon: int
    mae_recent: float
    mae_base: float
    n_recent: int
    n_base: int

    @property
    def ratio(self) -> float:
        return self.mae_recent / self.mae_base

    def describe(self) -> str:
        return (f"{self.horizon} sa: son {RECENT_DAYS} gün MAE {self.mae_recent:.1f} km/s, önceki "
                f"{BASELINE_DAYS} gün {self.mae_base:.1f} (×{self.ratio:.2f}; n {self.n_recent}/{self.n_base})")


async def window_stats(session: Any, day: date) -> list[Degradation]:
    """Her (lokasyon, ufuk) için son RECENT_DAYS ve ondan önceki BASELINE_DAYS günün MAE'si."""
    recent_lo = day - timedelta(days=RECENT_DAYS)
    rows = (await session.execute(_WINDOW_SQL, {
        "day": day, "recent_lo": recent_lo, "base_lo": recent_lo - timedelta(days=BASELINE_DAYS),
    })).all()
    return [Degradation(r.code, int(r.horizon_hours), float(r.mae_recent or 0), float(r.mae_base or 0),
                        int(r.n_recent or 0), int(r.n_base or 0)) for r in rows]


def degraded_locations(stats: list[Degradation]) -> tuple[dict[str, list[Degradation]], set[str]]:
    """(kötüleşen lokasyon → ufuklar, karar verilebilecek kadar verisi olan lokasyonlar)."""
    bad: dict[str, list[Degradation]] = {}
    judged: set[str] = set()
    for s in stats:
        if s.n_recent < MIN_RECENT_N or s.n_base < MIN_BASELINE_N or s.mae_base <= 0:
            continue
        judged.add(s.code)
        if s.ratio > DEGRADE_RATIO:
            bad.setdefault(s.code, []).append(s)
    return bad, judged


async def summary_lines(session: Any, day: date) -> list[str]:
    rows = (await session.execute(_DAY_SQL, {"day": day})).all()
    if not rows:
        return [f"Tahmin hatası ({day}): ölçülebilir tahmin yok"]
    by_code: dict[str, dict[int, tuple[float, int]]] = {}
    kinds: dict[str, set[str]] = {}
    for r in rows:
        by_code.setdefault(r.code, {})[int(r.horizon_hours)] = (float(r.mae), int(r.n))
        kinds.setdefault(r.code, set()).update(k for k in (r.kinds or "").split(",") if k)
    lines = [f"Tahmin hatası ({day}, MAE km/s, {'/'.join(str(h) for h in HORIZONS)} sa):"]
    for code in sorted(by_code):
        vals = by_code[code]
        cells = "/".join(f"{vals[h][0]:.1f}" if h in vals else "-" for h in HORIZONS)
        kind = f", {'+'.join(sorted(kinds[code]))}" if kinds.get(code) else ""
        lines.append(f"  • {code} {cells} (n {max(n for _, n in vals.values())}{kind})")
    return lines
