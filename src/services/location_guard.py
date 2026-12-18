"""Lokasyon eşlemesinin kendini koruması (plan 3.3) ve yön takası şüphesi: saf karar fonksiyonları.

sync_location_segments (location_worker) DB'den okur, burada karar verir, sonra yazar ve alarm üretir.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import timedelta

from src.services.location_mapping import Candidate, bearing_diff

MAX_DISTANCE_M = 200.0
MAX_BEARING_DIFF = 45.0
LIVE_WINDOW = timedelta(hours=24)
RECOMPUTE_HINT = "python -m src.scripts.recompute_location_history --codes {code} --dry-run"

# Faz 3b'de düşük güvenle eşlenen (gidiş, dönüş) çiftleri: yön takası canlı veriyle izlenir.
SWAP_WATCH: tuple[tuple[str, str], ...] = (
    ("D100_KARTAL", "D100_KARTAL_DONUS"),
    ("KUMKAPI", "KUMKAPI_DONUS"),
)
# 1 sa tahmini lag_1'i, yani eşlenen yönün kendi son ölçümünü izler; takası ayırt edemez. 24 sa
# tahmininde modelin o yön için öğrendiği gün içi şekil baskın.
SWAP_HORIZON_HOURS = 24
SWAP_WINDOW = timedelta(days=7)
SWAP_MIN_HOURS = 72


@dataclass(frozen=True)
class LocationMapping:
    id: int
    code: str
    lat: float
    lon: float
    segment_ids: tuple[int, ...]
    bearing: float | None


def lost_segments(m: LocationMapping, in_geometry: set[int], live: set[int]) -> tuple[int, ...]:
    """Geometride olmayan ya da son 24 saatte verisi gelmeyen segmentler."""
    return tuple(s for s in m.segment_ids if s not in in_geometry or s not in live)


def pick_replacement(
    m: LocationMapping, candidates: Sequence[Candidate], live: set[int], taken: set[int],
) -> Candidate | None:
    """Saklı açıyla ±45° uyumlu, son 24 saatte verisi olan en yakın (≤ 200 m) segment."""
    if m.bearing is None:
        return None
    for c in sorted(candidates, key=lambda c: (c.distance_m, c.segment_id)):
        if c.distance_m > MAX_DISTANCE_M:
            break
        if c.segment_id in taken or c.segment_id not in live or c.bearing is None:
            continue
        if bearing_diff(c.bearing, m.bearing) <= MAX_BEARING_DIFF:
            return c
    return None


@dataclass(frozen=True)
class RemapPlan:
    mapping: LocationMapping
    lost: tuple[int, ...]
    replacements: dict[int, Candidate]
    new_ids: tuple[int, ...] | None  # None: en az bir segmente aday yok, eşleme değişmez

    def describe(self) -> str:
        old = list(self.mapping.segment_ids)
        if self.new_ids is None:
            return (f"{self.mapping.code} {old}: {list(self.lost)} geometride yok ya da 24 saattir verisiz; "
                    f"±{MAX_BEARING_DIFF:.0f}° ve ≤ {MAX_DISTANCE_M:.0f} m içinde veri gelen aday yok. "
                    "Eşleme silinmedi; elle seçim gerekli.")
        parts = [
            f"{s} → {c.segment_id} ({c.distance_m:.0f} m, açı farkı "
            f"{bearing_diff(c.bearing, self.mapping.bearing):.0f}°)"
            for s, c in self.replacements.items()
        ]
        return (f"{self.mapping.code} {old} → {list(self.new_ids)}: " + "; ".join(parts)
                + ". Geçmiş saatler eski segmentle kaldı; gerekirse: "
                + RECOMPUTE_HINT.format(code=self.mapping.code))


def plan_remap(
    m: LocationMapping, lost: tuple[int, ...], candidates: Sequence[Candidate], live: set[int],
) -> RemapPlan:
    taken = set(m.segment_ids)
    replacements: dict[int, Candidate] = {}
    for s in lost:
        c = pick_replacement(m, candidates, live, taken)
        if c is None:
            return RemapPlan(m, lost, {}, None)
        replacements[s] = c
        taken.add(c.segment_id)
    new_ids = tuple(replacements[s].segment_id if s in replacements else s for s in m.segment_ids)
    return RemapPlan(m, lost, replacements, new_ids)


def coverage_ratio(live_segments: int, geometry_segments: int) -> float:
    """Son 24 saatte verisi gelen segment / geometrideki segment. Geometri boşsa 0 (karar verilemez)."""
    return live_segments / geometry_segments if geometry_segments else 0.0


def too_many_broken(n_broken: int, max_remaps: int) -> bool:
    """Aynı turda çok sayıda lokasyonun kırılması tek tek kayıp değil, kaynak/geometri sorunudur."""
    return n_broken > max_remaps


@dataclass(frozen=True)
class SwapCheck:
    forward: str
    backward: str
    n: int
    mae_direct: tuple[float, float] | None = None
    mae_swapped: tuple[float, float] | None = None

    @property
    def enough(self) -> bool:
        return self.n >= SWAP_MIN_HOURS

    @property
    def suspect(self) -> bool:
        if not self.enough or self.mae_direct is None or self.mae_swapped is None:
            return False
        return all(d > s for d, s in zip(self.mae_direct, self.mae_swapped, strict=True))

    def describe(self) -> str:
        if self.mae_direct is None or self.mae_swapped is None:
            return f"{self.forward}/{self.backward}: eşleşen saat yok"
        (df, db), (sf, sb) = self.mae_direct, self.mae_swapped
        return (f"{self.forward}: canlı MAE {df:.1f}, takaslı {sf:.1f} km/s · {self.backward}: canlı MAE "
                f"{db:.1f}, takaslı {sb:.1f} km/s ({SWAP_HORIZON_HOURS} sa ufku, son "
                f"{SWAP_WINDOW.days} gün, {self.n} saat)")

    def as_dict(self) -> dict:
        return {
            "pair": [self.forward, self.backward], "n": self.n,
            "mae_direct": self.mae_direct and [round(x, 2) for x in self.mae_direct],
            "mae_swapped": self.mae_swapped and [round(x, 2) for x in self.mae_swapped],
            "suspect": self.suspect,
        }


def swap_check(forward: str, backward: str, rows: Iterable[tuple[float, float, float, float]]) -> SwapCheck:
    """rows: aynı saat için (tahmin gidiş, tahmin dönüş, ölçüm gidiş, ölçüm dönüş)."""
    data = [tuple(map(float, r)) for r in rows]
    if not data:
        return SwapCheck(forward, backward, 0)
    n = len(data)

    def mae(pairs: Iterable[tuple[float, float]]) -> float:
        return sum(abs(p - a) for p, a in pairs) / n

    direct = (mae((pf, af) for pf, _, af, _ in data), mae((pb, ab) for _, pb, _, ab in data))
    swapped = (mae((pf, ab) for pf, _, _, ab in data), mae((pb, af) for _, pb, af, _ in data))
    return SwapCheck(forward, backward, n, direct, swapped)
