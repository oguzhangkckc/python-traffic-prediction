"""
Segment geometrisinden komşuluk grafı.

Geometri kaynağı (biri yeterli):
  - DB'den: `python -m src.segment_forecast.cli export-geometry --out geometry.json`
  - API'den: GET /api/v1/segments/geometry yanıtı (compact [id, district, [[lon,lat],...]])
  - JSON liste: [{segment_id, coordinates: [[lat, lon], ...], district}]

Koordinat sırası (lat/lon) otomatik algılanır (İstanbul'da lat≈41 > lon≈29).

Kenarlar:
  down  : A'nın bitiş noktası ≈ B'nin başlangıç noktası (≤ snap_m)  → B, A'nın akış yönündeki komşusu
  up    : down'ın tersi
  down2 : iki adım downstream
  near  : orta noktası ≤ radius_m olan en yakın k segment (yönsüz, yedek)

Kuyruklar akış yönünün tersine (upstream) büyüdüğü için downstream komşunun anomalisi kısa
ufuklarda güçlü bir öncü göstergedir.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import scipy.sparse as sp

logger = logging.getLogger(__name__)

_M_PER_DEG = 111_320.0


@dataclass
class SegmentGeometry:
    seg_ids: np.ndarray         # (G,) int64
    start: np.ndarray           # (G, 2) lat, lon
    end: np.ndarray             # (G, 2)
    mid: np.ndarray             # (G, 2)
    length_m: np.ndarray        # (G,)
    district: list[str | None]


def load_geometry(path: str | Path) -> SegmentGeometry:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "segments" in raw:
        raw = raw["segments"]
    items = []
    for it in raw:
        if isinstance(it, dict):
            items.append((int(it["segment_id"]), it.get("district"), it["coordinates"]))
        else:  # compact: [segment_id, district, coords]
            items.append((int(it[0]), it[1], it[2]))
    items = [i for i in items if i[2] and len(i[2]) >= 2]
    # koordinat sırası tespiti
    sample = np.array([pt[:2] for _, _, c in items[:500] for pt in c[:2]], dtype=float)
    lat_first = bool(sample[:, 0].mean() > sample[:, 1].mean()) if len(sample) else True

    seg_ids, start, end, mid, length, district = [], [], [], [], [], []
    for sid, dist, coords in items:
        pts = np.array([p[:2] for p in coords if p is not None and len(p) >= 2], dtype=float)
        if len(pts) < 2:
            continue
        if not lat_first:
            pts = pts[:, ::-1]
        seg_ids.append(sid)
        start.append(pts[0])
        end.append(pts[-1])
        mid.append(pts.mean(axis=0))
        dlat = np.diff(pts[:, 0]) * _M_PER_DEG
        dlon = np.diff(pts[:, 1]) * _M_PER_DEG * np.cos(np.radians(pts[:-1, 0]))
        length.append(float(np.hypot(dlat, dlon).sum()))
        district.append(dist)
    order = np.argsort(seg_ids)
    return SegmentGeometry(
        seg_ids=np.array(seg_ids, dtype=np.int64)[order],
        start=np.array(start)[order],
        end=np.array(end)[order],
        mid=np.array(mid)[order],
        length_m=np.array(length, dtype=np.float32)[order],
        district=[district[i] for i in order],
    )


def _to_xy(latlon: np.ndarray, lat0: float) -> np.ndarray:
    return np.column_stack([
        latlon[:, 0] * _M_PER_DEG,
        latlon[:, 1] * _M_PER_DEG * np.cos(np.radians(lat0)),
    ])


@dataclass
class SegmentGraph:
    down: sp.csr_matrix   # (S, S) satır-normalize
    up: sp.csr_matrix
    down2: sp.csr_matrix
    near: sp.csr_matrix
    n_down: np.ndarray    # (S,)
    n_up: np.ndarray

    def save(self, path: Path) -> None:
        np.savez_compressed(
            path,
            **{f"{n}_{a}": getattr(getattr(self, n), a) for n in ("down", "up", "down2", "near")
               for a in ("data", "indices", "indptr")},
            shape=np.array(self.down.shape),
            n_down=self.n_down, n_up=self.n_up,
        )

    @classmethod
    def load(cls, path: Path) -> "SegmentGraph":
        z = np.load(path)
        shape = tuple(z["shape"])
        mats = {
            n: sp.csr_matrix((z[f"{n}_data"], z[f"{n}_indices"], z[f"{n}_indptr"]), shape=shape)
            for n in ("down", "up", "down2", "near")
        }
        return cls(**mats, n_down=z["n_down"], n_up=z["n_up"])

    @classmethod
    def empty(cls, S: int) -> "SegmentGraph":
        z = sp.csr_matrix((S, S), dtype=np.float32)
        return cls(z, z, z, z, np.zeros(S, np.int16), np.zeros(S, np.int16))


def _row_normalize(m: sp.csr_matrix) -> sp.csr_matrix:
    m = m.tocsr().astype(np.float32)
    m.setdiag(0)
    m.eliminate_zeros()
    m.data[:] = 1.0
    deg = np.asarray(m.sum(axis=1)).ravel()
    inv = np.where(deg > 0, 1.0 / np.maximum(deg, 1), 0.0).astype(np.float32)
    return sp.diags(inv) @ m


def build_graph(
    seg_ids: np.ndarray,
    geom: SegmentGeometry | None,
    snap_m: float = 25.0,
    near_k: int = 6,
    near_radius_m: float = 400.0,
) -> SegmentGraph:
    S = len(seg_ids)
    if geom is None or len(geom.seg_ids) == 0:
        return SegmentGraph.empty(S)
    from scipy.spatial import cKDTree

    pos = np.searchsorted(geom.seg_ids, seg_ids)
    pos = np.minimum(pos, len(geom.seg_ids) - 1)
    has = geom.seg_ids[pos] == seg_ids
    idx = np.where(has)[0]          # panel satır indeksleri (geometrisi olan)
    g = pos[has]
    if len(idx) == 0:
        return SegmentGraph.empty(S)
    lat0 = float(geom.mid[g, 0].mean())
    start_xy = _to_xy(geom.start[g], lat0)
    end_xy = _to_xy(geom.end[g], lat0)
    mid_xy = _to_xy(geom.mid[g], lat0)

    # downstream: end(A) ≈ start(B)
    tree_start = cKDTree(start_xy)
    pairs = tree_start.query_ball_point(end_xy, r=snap_m)
    rows, cols = [], []
    for a, bs in enumerate(pairs):
        for b in bs:
            if b != a:
                # ters yön (B'nin sonu A'nın başı) aynı fiziksel yolun karşı şeridi olabilir → atla
                if np.hypot(*(end_xy[b] - start_xy[a])) < snap_m and np.hypot(*(start_xy[b] - end_xy[a])) < snap_m:
                    continue
                rows.append(idx[a])
                cols.append(idx[b])
    down_bin = sp.csr_matrix((np.ones(len(rows), np.float32), (rows, cols)), shape=(S, S))
    up_bin = down_bin.T.tocsr()
    down2_bin = (down_bin @ down_bin).tocsr()

    tree_mid = cKDTree(mid_xy)
    k = min(near_k + 1, len(idx))
    dist, nn = tree_mid.query(mid_xy, k=k)
    if k == 1:
        dist, nn = dist[:, None], nn[:, None]
    nr, nc = [], []
    for a in range(len(idx)):
        for d, b in zip(dist[a], nn[a]):
            if b != a and d <= near_radius_m:
                nr.append(idx[a])
                nc.append(idx[b])
    near_bin = sp.csr_matrix((np.ones(len(nr), np.float32), (nr, nc)), shape=(S, S))

    n_down = np.asarray((down_bin > 0).sum(axis=1)).ravel().astype(np.int16)
    n_up = np.asarray((up_bin > 0).sum(axis=1)).ravel().astype(np.int16)
    logger.info(
        "Graf: %d/%d segmentin geometrisi var; ort. downstream=%.2f, upstream=%.2f, near=%.2f",
        len(idx), S, n_down.mean(), n_up.mean(), near_bin.getnnz() / max(S, 1),
    )
    return SegmentGraph(
        down=_row_normalize(down_bin), up=_row_normalize(up_bin),
        down2=_row_normalize(down2_bin), near=_row_normalize(near_bin),
        n_down=n_down, n_up=n_up,
    )


def segment_static(seg_ids: np.ndarray, geom: SegmentGeometry | None, district_names: list[str] | None = None):
    """Segment başına uzunluk ve ilçe kodu (0 = bilinmiyor). district_names verilirse aynı kodlama kullanılır."""
    S = len(seg_ids)
    length = np.full(S, np.nan, np.float32)
    district = [None] * S
    if geom is not None and len(geom.seg_ids):
        pos = np.minimum(np.searchsorted(geom.seg_ids, seg_ids), len(geom.seg_ids) - 1)
        has = geom.seg_ids[pos] == seg_ids
        length[has] = geom.length_m[pos[has]]
        for i in np.where(has)[0]:
            district[i] = geom.district[pos[i]]
    if district_names is None:
        district_names = sorted({d for d in district if d})
    code = {n: i + 1 for i, n in enumerate(district_names)}
    district_id = np.array([code.get(d, 0) if d else 0 for d in district], dtype=np.int16)
    return length, district_id, district_names
