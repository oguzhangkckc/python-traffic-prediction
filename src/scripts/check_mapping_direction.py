"""Lokasyon eşlemesinin gidiş/dönüş yönünü bağımsız bir referansla doğrular (salt okunur).

Referans: modellerin eğitildiği 2025 İBB dedektör verisi, datasets_for_preprocessing/locations/<kod>.csv
(preprocess_locations: gidiş = dedektörün GIDISHIZ'i, dönüş = DONUSHIZ'i; ham kaynak 01_fsm_veritalebi.csv).
Güncel: bin deposundaki 15 dk özetlerden, DB'deki güncel eşlemeyle (traffic_locations.segment_ids),
canlıdaki hesapla (hourly_from_bins) saatlik lokasyon hızı.

İkisinden hafta içi, tatil olmayan günlerin Europe/Istanbul saatine göre 24 saatlik ortalama hız profili
çıkarılır. Her gidiş/dönüş çifti için düz (gidiş↔gidiş, dönüş↔dönüş) ve takaslı (gidiş↔dönüş) Pearson r
ve MAE hesaplanır. 2025 verisinin saat dilimi şüphesi için referans 0 ve ±3 saat kaydırılarak denenir;
kayma, takastan bağımsız bir ölçütle seçilir (her çiftte iki atamadan iyi olanın r'si, çiftler üzerinden
ortalaması). Hiçbir şey yazmaz; DB'den yalnız eşlemeyi okur.

Kullanım:
  python -m src.scripts.check_mapping_direction --store ./segment_bins --from 2026-11-14 --to 2026-12-16 \\
      [--codes D100_15TEMMUZ_AVRUPA,D100_KARTAL,KUMKAPI] [--out docs/reports/yon_dogrulama.md]
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from src.data.preprocessors.holiday_calendar import is_holiday
from src.services.location_measurements import MappedLocation, hourly_from_bins

LOCAL_TZ = "Europe/Istanbul"
DEFAULT_CSV_DIR = "datasets_for_preprocessing/locations"
PRIORITY = ("D100_15TEMMUZ_AVRUPA", "D100_KARTAL", "KUMKAPI")
SHIFTS = (0, -3, 3)
# Veriye bakmadan sabitlendi: Δr = ort. r(düz) − ort. r(takaslı), ΔMAE = ort. MAE(takaslı) − ort. MAE(düz)
MIN_R_MARGIN = 0.10
# Gün içi değişimi bundan küçük (düz) bir profilde korelasyon şekil değil gürültü ölçer
FLAT_KMH = 10.0
# Ek sağlamlık kontrolü: güncel veriyle aynı mevsim (okul dönemi)
SEASON = (date(2025, 9, 15), date(2025, 11, 30))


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
            return "takas şüphesi"
        return "belirsiz"


def _profile(local_times: pd.Series, speeds: pd.Series) -> Profile:
    frame = pd.DataFrame({"t": local_times.to_numpy(), "v": speeds.to_numpy(dtype=float)})
    frame = frame[frame["v"] > 0]
    day = frame["t"].dt.date
    keep = (frame["t"].dt.weekday < 5) & ~day.map(is_holiday).astype(bool)
    frame = frame[keep]
    by_hour = frame.groupby(frame["t"].dt.hour)["v"].mean().reindex(range(24))
    return Profile(by_hour.to_numpy(dtype=float), int(frame["t"].dt.date.nunique()))


def reference_profile(csv_path: Path, shift_hours: int, period: tuple[date, date] | None = None) -> Profile:
    """2025 CSV'si: TARİH + ZAMAN yerel saat kabul edilir; shift_hours saat dilimi hatası varsayımıdır."""
    df = pd.read_csv(csv_path, encoding="utf-8-sig", usecols=["TARİH", "ZAMAN", "GIDISHIZ"])
    t = pd.to_datetime(df["TARİH"] + " " + df["ZAMAN"]) + pd.Timedelta(hours=shift_hours)
    speed = pd.to_numeric(df["GIDISHIZ"], errors="coerce")
    if period is not None:
        mask = (t.dt.date >= period[0]) & (t.dt.date <= period[1])
        t, speed = t[mask], speed[mask]
    return _profile(t, speed)


def current_profiles(store, locations: list[MappedLocation], lo: datetime, hi: datetime) -> dict[str, Profile]:
    seg_ids = np.array(sorted({s for loc in locations for s in loc.segment_ids}), dtype=np.int64)
    df = store.read_range(pd.Timestamp(lo), pd.Timestamp(hi), seg_ids)
    hourly = pd.DataFrame([(h.location_id, h.hour, h.speed) for h in hourly_from_bins(df, locations)],
                          columns=["location_id", "hour", "speed"])
    out = {}
    for loc in locations:
        rows = hourly[hourly["location_id"] == loc.id]
        local = pd.to_datetime(rows["hour"], utc=True).dt.tz_convert(LOCAL_TZ).dt.tz_localize(None)
        out[loc.code] = _profile(local, rows["speed"])
    return out


def amplitude(p: Profile) -> float:
    return float(np.nanmax(p.speed) - np.nanmin(p.speed))


def _r(a: np.ndarray, b: np.ndarray) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    return float(np.corrcoef(a[ok], b[ok])[0, 1]) if ok.sum() >= 3 else float("nan")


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


def choose_shift(results_by_shift: dict[int, list[PairResult]]) -> int:
    """Takastan bağımsız: her çiftte iki atamadan iyi olanın r'si, çiftler üzerinden ortalaması."""
    return max(SHIFTS, key=lambda s: (round(np.mean([p.best_r for p in results_by_shift[s]]), 6), s == 0))


def _fmt(pair: tuple[float, float]) -> str:
    return " / ".join(f"{x:.2f}" for x in pair)


def render(mapping: dict[str, tuple[int, ...]], csv_dir: Path, store_root: Path, lo: date, hi: date,
           by_shift: dict[int, list[PairResult]], shift: int, season: list[PairResult],
           ref: dict[str, Profile], cur: dict[str, Profile], missing: list[str]) -> str:
    lines = [
        "# Yön doğrulama raporu (salt okunur)",
        "",
        f"`python -m src.scripts.check_mapping_direction --store {store_root} --from {lo} --to {hi}` çıktısı.",
        "",
        "## Veri",
        f"- **Referans (2025):** `{csv_dir}/<kod>.csv`, modellerin eğitildiği İBB dedektör verisi "
        "(2025-01-01 → 2025-11-30, saatlik). Gidiş dosyası dedektörün `GIDISHIZ`'i, dönüş dosyası `DONUSHIZ`'i "
        "(`src/scripts/preprocess_locations.py`; ham kaynak `datasets_for_preprocessing/01_fsm_veritalebi.csv`). "
        "Her çiftin iki dosyası aynı dedektörden.",
        f"- **Güncel:** bin deposu `{store_root}`, {lo} → {hi} (UTC günleri), DB'deki güncel eşlemeyle "
        "canlıdaki saatlik hesap (`hourly_from_bins`: 15 dk bin'de segment medyanlarının ortalaması, saatte ≥ 2 bin).",
        "- **Profil:** hafta içi, tatil olmayan günler (`holiday_calendar.is_holiday`), Europe/Istanbul saatine "
        "göre 24 saatlik ortalama hız. Hız ≤ 0 atılır.",
        "- **Ölçüler:** düz = ref gidiş↔güncel gidiş, ref dönüş↔güncel dönüş; takaslı = ref gidiş↔güncel dönüş, "
        "ref dönüş↔güncel gidiş. Pearson r şekli, MAE seviyeyi de ölçer (TKM–dedektör seviye farkı MAE'ye girer, "
        "r'ye girmez).",
        f"- **Karar (veriye bakmadan sabit):** Δr = ort. r(düz) − ort. r(takaslı), ΔMAE = ort. MAE(takaslı) − "
        f"ort. MAE(düz). *uyumlu*: Δr ≥ {MIN_R_MARGIN:.2f} ve ΔMAE ≥ 0; *takas şüphesi*: Δr ≤ −{MIN_R_MARGIN:.2f} "
        "ve ΔMAE ≤ 0; diğerleri *belirsiz*.",
        "",
        "Kullanılan eşleme:",
        "",
        "| Kod | segment_ids |",
        "|---|---|",
    ]
    lines += [f"| {code} | {list(ids)} |" for code, ids in mapping.items()]
    lines += [
        "",
        "## Saat kayması",
        "Referansa 0 ve ±3 saat kayma uygulandı. Seçim takastan bağımsız: her çiftte düz ve takaslı atamadan "
        "iyi olanın ortalama r'si, çiftler üzerinden ortalandı; en yüksek olan seçildi (eşitlikte 0).",
        "",
        "| Kayma (sa) | ort. en iyi r |",
        "|---|---|",
    ]
    for s in SHIFTS:
        lines.append(f"| {s:+d} | {np.mean([p.best_r for p in by_shift[s]]):.3f}{' ← seçildi' if s == shift else ''} |")
    lines += [
        "",
        f"## Sonuç (kayma {shift:+d} sa)",
        "",
        "| Çift | n gün (2025 g/d · güncel g/d) | düz r (g / d) | düz MAE | takaslı r | takaslı MAE | Δr | ΔMAE | karar |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    season_by = {p.forward: p for p in season}
    for p in by_shift[shift]:
        lines.append(
            f"| {p.forward} / {p.backward} | {p.ref_days[0]}/{p.ref_days[1]} · {p.cur_days[0]}/{p.cur_days[1]} | "
            f"{_fmt(p.r_straight)} | {_fmt(p.mae_straight)} | {_fmt(p.r_swapped)} | {_fmt(p.mae_swapped)} | "
            f"{p.dr:+.2f} | {p.dmae:+.1f} | **{p.decision}** |"
        )
    lines += [
        "",
        f"Sağlamlık: referans yalnız {SEASON[0]} → {SEASON[1]} (güncel veriyle aynı mevsim, okul dönemi), aynı kayma:",
        "",
        "| Çift | Δr | ΔMAE | karar |",
        "|---|---|---|---|",
    ]
    for p in by_shift[shift]:
        q = season_by[p.forward]
        lines.append(f"| {q.forward} / {q.backward} | {q.dr:+.2f} | {q.dmae:+.1f} | {q.decision} |")
    if missing:
        lines += ["", "2025 verisi bulunmayan eşlemeli lokasyonlar: " + ", ".join(missing)]
    lines += ["", f"## Öncelikli çiftlerin profilleri (hafta içi, km/s, kayma {shift:+d} sa)", ""]
    for p in by_shift[shift]:
        if p.forward not in PRIORITY:
            continue
        f, b = p.forward, p.backward
        lines += [
            f"### {f} / {b}",
            "",
            "| saat (TR) | 2025 gidiş | 2025 dönüş | güncel gidiş | güncel dönüş |",
            "|---|---|---|---|---|",
        ]
        for h in range(24):
            vals = [ref[f].speed[h], ref[b].speed[h], cur[f].speed[h], cur[b].speed[h]]
            lines.append(f"| {h:02d} | " + " | ".join("-" if not np.isfinite(v) else f"{v:.0f}" for v in vals) + " |")
        amps = [amplitude(x) for x in (ref[f], ref[b], cur[f], cur[b])]
        lines += ["", "Genlik (maks − min, km/s): " + " · ".join(
            f"{name} {v:.0f}" for name, v in zip(("2025 gidiş", "2025 dönüş", "güncel gidiş", "güncel dönüş"),
                                                 amps, strict=True)
        ) + f". Genliği < {FLAT_KMH:.0f} km/s olan yönde r gürültüye dayanır.", ""]
    return "\n".join(lines).rstrip() + "\n"


async def _load_mapping() -> list[MappedLocation]:
    from src.infrastructure.database.connection import AsyncSessionLocal, engine
    from src.services.location_measurements import load_mapped_locations

    try:
        async with AsyncSessionLocal() as session:
            return await load_mapped_locations(session)
    finally:
        await engine.dispose()


def run(store_root: Path, csv_dir: Path, lo: date, hi: date, codes: list[str] | None,
        locations: list[MappedLocation]) -> tuple[str, dict[int, list[PairResult]], int]:
    from src.segment_forecast.store import BinStore

    by_code = {loc.code: loc for loc in locations}
    wanted = [c for c in by_code if codes is None or c in codes or c.removesuffix("_DONUS") in codes]
    missing = [c for c in wanted if not (csv_dir / f"{c.lower()}.csv").exists()]
    usable = [c for c in wanted if c not in missing]
    pairs = pairs_of(usable)
    used = sorted({c for p in pairs for c in p}, key=wanted.index)
    start = datetime(lo.year, lo.month, lo.day, tzinfo=timezone.utc)
    end = datetime(hi.year, hi.month, hi.day, tzinfo=timezone.utc) + timedelta(days=1)
    cur = current_profiles(BinStore(store_root), [by_code[c] for c in used], start, end)

    by_shift, refs = {}, {}
    for s in SHIFTS:
        refs[s] = {c: reference_profile(csv_dir / f"{c.lower()}.csv", s) for c in used}
        by_shift[s] = [compare(f, b, refs[s], cur) for f, b in pairs]
    shift = choose_shift(by_shift)
    season_ref = {c: reference_profile(csv_dir / f"{c.lower()}.csv", shift, SEASON) for c in used}
    season = [compare(f, b, season_ref, cur) for f, b in pairs]
    mapping = {c: by_code[c].segment_ids for c in used}
    report = render(mapping, csv_dir, store_root, lo, hi, by_shift, shift, season, refs[shift], cur, missing)
    return report, by_shift, shift


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--store", default=None, help="bin deposu; varsayılan SEGFC_BINS_DIR")
    parser.add_argument("--csv-dir", default=DEFAULT_CSV_DIR)
    parser.add_argument("--from", dest="start", required=True, help="UTC günü, dahil")
    parser.add_argument("--to", dest="end", required=True, help="UTC günü, dahil")
    parser.add_argument("--codes", default=None, help="gidiş kodları, virgüllü (varsayılan: tüm eşlemeli çiftler)")
    parser.add_argument("--out", default=None, help="markdown raporun yazılacağı dosya; yoksa stdout")
    a = parser.parse_args()
    from config.settings import get_settings

    store_root = Path(a.store or get_settings().segment_forecast.bins_dir)
    codes = [c.strip() for c in a.codes.split(",")] if a.codes else None
    locations = asyncio.run(_load_mapping())
    report, _, _ = run(store_root, Path(a.csv_dir), date.fromisoformat(a.start), date.fromisoformat(a.end),
                       codes, locations)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(report, encoding="utf-8")
        print(f"Rapor yazıldı: {a.out}")
    else:
        print(report)


if __name__ == "__main__":
    main()
