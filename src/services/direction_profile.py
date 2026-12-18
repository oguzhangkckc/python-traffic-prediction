"""Gidiş/dönüş eşlemesinin bağımsız referansla doğrulanması: saf profil karşılaştırması
(check_mapping_direction betiği, retrain kapısı, günlük takas kontrolü).

Referans: modellerin eğitildiği 2025 İBB dedektör verisinin hafta içi, tatil olmayan günlerdeki 24 saatlik
(Europe/Istanbul) ortalama hız profili. CSV'ler imaja girmediği için profil
src/services/reference/detector_profiles_2025.json'da tutulur
(`python -m src.scripts.check_mapping_direction --export-reference` üretir).
Güncel profil canlıda traffic_measurements'tan (tkm_segment), betikte bin deposundan çıkar; ikisi de aynı
saatlik hesaptır (hourly_from_bins = hourly_from_15m).

Yeniden eğitimden sonra yeni modele karşı takas görünmez (model eşlenen yönün verisini öğrenir); bu yüzden
retrain kapısı ve yeniden eğitilmiş çiftlerin günlük takas kontrolü bu modülü kullanır.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src.data.preprocessors.holiday_calendar import is_holiday

LOCAL_TZ = "Europe/Istanbul"
PRIORITY = ("D100_15TEMMUZ_AVRUPA", "D100_KARTAL", "KUMKAPI")
# Veriye bakmadan sabitlendi: Δr = ort. r(düz) − ort. r(takaslı), ΔMAE = ort. MAE(takaslı) − ort. MAE(düz)
MIN_R_MARGIN = 0.10
# Gün içi değişimi bundan küçük (düz) bir profilde korelasyon şekil değil gürültü ölçer
FLAT_KMH = 10.0
REFERENCE_PATH = Path(__file__).resolve().parent / "reference" / "detector_profiles_2025.json"
CURRENT_WINDOW = timedelta(days=28)
SUSPECT = "takas şüphesi"


@dataclass(frozen=True)
class Profile:
    speed: np.ndarray       # (24,) yerel saat başına ortalama km/s; verisiz saat NaN
    days: int


@dataclass(frozen=True)
class PairResult:
    forward: str
    backward: str
    ref_days: tuple[int, int]
    cur_days: tuple[int, int]
    r_straight: tuple[float, float]
    mae_straight: tuple[float, float]
    r_swapped: tuple[float, float]
    mae_swapped: tuple[float, float]

    @property
    def dr(self) -> float:
        return float(np.mean(self.r_straight) - np.mean(self.r_swapped))

    @property
    def dmae(self) -> float:
        return float(np.mean(self.mae_swapped) - np.mean(self.mae_straight))

    @property
    def best_r(self) -> float:
        return float(max(np.mean(self.r_straight), np.mean(self.r_swapped)))

    @property
    def decision(self) -> str:
        if self.dr >= MIN_R_MARGIN and self.dmae >= 0:
            return "uyumlu"
        if self.dr <= -MIN_R_MARGIN and self.dmae <= 0:
            return SUSPECT
        return "belirsiz"

    def describe(self) -> str:
        return (f"{self.forward}/{self.backward}: 2025 dedektör profiline karşı Δr {self.dr:+.2f}, "
                f"ΔMAE {self.dmae:+.1f} km/s → {self.decision} (güncel {self.cur_days[0]}/{self.cur_days[1]} gün)")

    def as_dict(self) -> dict[str, Any]:
        return {"pair": [self.forward, self.backward], "dr": round(self.dr, 3), "dmae": round(self.dmae, 2),
                "decision": self.decision, "cur_days": list(self.cur_days)}


def profile_of(local_times: pd.Series, speeds: pd.Series) -> Profile:
    frame = pd.DataFrame({"t": local_times.to_numpy(), "v": speeds.to_numpy(dtype=float)})
    frame = frame[frame["v"] > 0]
    day = frame["t"].dt.date
    keep = (frame["t"].dt.weekday < 5) & ~day.map(is_holiday).astype(bool)
    frame = frame[keep]
    by_hour = frame.groupby(frame["t"].dt.hour)["v"].mean().reindex(range(24))
    return Profile(by_hour.to_numpy(dtype=float), int(frame["t"].dt.date.nunique()))


def amplitude(p: Profile) -> float:
    return float(np.nanmax(p.speed) - np.nanmin(p.speed))


def _r(a: np.ndarray, b: np.ndarray) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < 3 or np.ptp(a[ok]) == 0 or np.ptp(b[ok]) == 0:
        return float("nan")
    return float(np.corrcoef(a[ok], b[ok])[0, 1])


def _mae(a: np.ndarray, b: np.ndarray) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    return float(np.abs(a[ok] - b[ok]).mean()) if ok.any() else float("nan")


def compare(forward: str, backward: str, ref: dict[str, Profile], cur: dict[str, Profile]) -> PairResult:
    rf, rb, cf, cb = ref[forward].speed, ref[backward].speed, cur[forward].speed, cur[backward].speed
    return PairResult(
        forward, backward,
        (ref[forward].days, ref[backward].days), (cur[forward].days, cur[backward].days),
        (_r(rf, cf), _r(rb, cb)), (_mae(rf, cf), _mae(rb, cb)),
        (_r(rf, cb), _r(rb, cf)), (_mae(rf, cb), _mae(rb, cf)),
    )


def pairs_of(codes: list[str]) -> list[tuple[str, str]]:
    pairs = [(c, f"{c}_DONUS") for c in codes if not c.endswith("_DONUS") and f"{c}_DONUS" in codes]
    return sorted(pairs, key=lambda p: (p[0] not in PRIORITY, PRIORITY.index(p[0]) if p[0] in PRIORITY else 0, p[0]))


def save_reference(path: Path, profiles: dict[str, Profile], meta: dict[str, Any]) -> None:
    data = {
        "meta": meta,
        "profiles": {
            code: {"days": p.days, "speed": [None if not np.isfinite(v) else round(float(v), 3) for v in p.speed]}
            for code, p in sorted(profiles.items())
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def load_reference(path: Path = REFERENCE_PATH) -> dict[str, Profile]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        code: Profile(np.array([np.nan if v is None else v for v in p["speed"]], dtype=float), int(p["days"]))
        for code, p in data["profiles"].items()
    }


_HOURLY_SQL = """
    SELECT location_id, time, average_speed FROM traffic_measurements
    WHERE location_id = ANY(:ids) AND source = 'tkm_segment' AND time >= :lo AND time < :hi
      AND average_speed IS NOT NULL
"""


async def current_profiles(session: Any, ids: dict[str, int], lo: datetime, hi: datetime) -> dict[str, Profile]:
    from sqlalchemy import text

    rows = (await session.execute(text(_HOURLY_SQL), {"ids": list(ids.values()), "lo": lo, "hi": hi})).all()
    frame = pd.DataFrame(rows, columns=["location_id", "time", "speed"])
    out = {}
    for code, loc_id in ids.items():
        sub = frame[frame["location_id"] == loc_id]
        local = pd.to_datetime(sub["time"], utc=True).dt.tz_convert(LOCAL_TZ).dt.tz_localize(None)
        out[code] = profile_of(local, sub["speed"])
    return out


async def check_pairs(
    session: Any, ids: dict[str, int], now: datetime, reference: dict[str, Profile] | None = None,
    window: timedelta = CURRENT_WINDOW,
) -> list[PairResult]:
    """ids: eşlemeli aktif lokasyonlar (kod → id). Referansı ve iki yönde de güncel verisi olan çiftler."""
    reference = load_reference() if reference is None else reference
    usable = [c for c in ids if c in reference]
    pairs = pairs_of(usable)
    used = {c: ids[c] for p in pairs for c in p}
    if not used:
        return []
    cur = await current_profiles(session, used, now - window, now)
    return [compare(f, b, reference, cur) for f, b in pairs if cur[f].days and cur[b].days]
