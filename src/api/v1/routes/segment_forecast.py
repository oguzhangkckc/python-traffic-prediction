"""
Segment tahmini endpoint'leri (yalnız okur; tahminleri worker'ın generate_segment_forecasts job'u yazar):
  GET /segments/forecast?horizon=60            Redis segfc:h:{dk}, ham JSON (yoksa 404, desteklenmeyen ufuk 422)
  GET /segments/forecast/meta                  segfc:meta: sürüm, issued_at, ufuk başına sunulan tahminci, backtest
  GET /segments/forecast/segment/{segment_id}  segfc:seg hash'inden tek segmentin tüm ufukları
  GET /segments/forecast/metrics?hours=24      segment_forecast_metrics: ufuk başına n-ağırlıklı canlı doğruluk
                                               + meta.backtest; jam_* = gerçek sınıf ≥ 4 (Yoğun + Çok Yoğun;
                                               2026-12-21'den önceki satırlarda ≥ 3)
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import text

from config.settings import get_settings
from src.infrastructure.cache.redis_manager import get_redis
from src.infrastructure.database.connection import AsyncSessionLocal
from src.segment_forecast.evaluate import JAM_MIN_CLASS

router = APIRouter(prefix="/segments/forecast", tags=["segment-forecast"])

META_KEY = "segfc:meta"
SEG_KEY = "segfc:seg"
HORIZON_KEY = "segfc:h:{h}"
MAX_METRIC_HOURS = 90 * 24
_NO_FORECAST = "Segment tahmini yok (model artefaktı yüklenmemiş ya da tahmin süresi dolmuş)"

_METRICS_SQL = """
    SELECT horizon_min,
           count(*)                                                                         AS hours,
           sum(n)                                                                           AS n,
           sum(n * mae_kmh) / NULLIF(sum(n) FILTER (WHERE mae_kmh IS NOT NULL), 0)          AS mae_kmh,
           sum(n * class_acc) / NULLIF(sum(n) FILTER (WHERE class_acc IS NOT NULL), 0)      AS class_acc,
           sum(n * macro_f1) / NULLIF(sum(n) FILTER (WHERE macro_f1 IS NOT NULL), 0)        AS macro_f1,
           sum(n * persistence_mae_kmh)
               / NULLIF(sum(n) FILTER (WHERE persistence_mae_kmh IS NOT NULL), 0)           AS persistence_mae_kmh,
           sum(jam_n)                                                                       AS jam_n,
           sum(jam_n * jam_mae_kmh) / NULLIF(sum(jam_n) FILTER (WHERE jam_mae_kmh IS NOT NULL), 0) AS jam_mae_kmh,
           sum(jam_n * persistence_jam_mae_kmh)
               / NULLIF(sum(jam_n) FILTER (WHERE persistence_jam_mae_kmh IS NOT NULL), 0)   AS persistence_jam_mae_kmh,
           array_agg(DISTINCT served) FILTER (WHERE served IS NOT NULL)                     AS served,
           array_agg(DISTINCT model_version) FILTER (WHERE model_version IS NOT NULL)       AS versions
    FROM segment_forecast_metrics
    WHERE target_bin >= :since
    GROUP BY horizon_min
    ORDER BY horizon_min
"""


async def _redis():
    try:
        return await get_redis()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Redis'e ulaşılamadı: {type(exc).__name__}") from exc


async def _get(key: str) -> str | None:
    redis = await _redis()
    try:
        return await redis.get(key)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Redis okunamadı: {type(exc).__name__}") from exc


async def _meta() -> dict | None:
    raw = await _get(META_KEY)
    return json.loads(raw) if raw else None


def _json(raw: str) -> Response:
    return Response(content=raw, media_type="application/json")


def _round(x, nd: int = 3):
    return None if x is None else round(float(x), nd)


@router.get("")
async def get_segment_forecast(horizon: int = Query(..., ge=1, description="ufuk (dk), örn. 15, 60, 1440")):
    """Tüm segmentlerin seçilen ufuktaki tahmini: segments = [[segment_id, hız km/s, sınıf 1-4], ...]."""
    meta = await _meta()
    supported = [int(h) for h in (meta or {}).get("horizons_min") or get_settings().segment_forecast.horizons]
    if horizon not in supported:
        raise HTTPException(status_code=422, detail=f"Desteklenmeyen ufuk: {horizon} dk. Desteklenen: {supported}")
    raw = await _get(HORIZON_KEY.format(h=horizon))
    if not raw:
        raise HTTPException(status_code=404, detail=_NO_FORECAST)
    return _json(raw)


@router.get("/meta")
async def get_segment_forecast_meta():
    raw = await _get(META_KEY)
    if not raw:
        raise HTTPException(status_code=404, detail=_NO_FORECAST)
    return _json(raw)


@router.get("/segment/{segment_id}")
async def get_segment_forecast_for_segment(segment_id: int):
    redis = await _redis()
    try:
        raw = await redis.hget(SEG_KEY, str(segment_id))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Redis okunamadı: {type(exc).__name__}") from exc
    if not raw:
        raise HTTPException(status_code=404, detail=f"Segment {segment_id} için tahmin yok")
    meta = await _meta() or {}
    origin = meta.get("origin_bin_start")
    served = meta.get("served") or {}
    forecasts = []
    for h, speed, cls in json.loads(raw):
        target = (datetime.fromisoformat(origin) + timedelta(minutes=int(h))).isoformat() if origin else None
        forecasts.append({"horizon_min": h, "speed_kmh": speed, "congestion_class": cls,
                          "target_start": target, "served": served.get(str(h))})
    return {"segment_id": segment_id, "version": meta.get("version"), "issued_at": meta.get("issued_at"),
            "forecasts": forecasts}


@router.get("/metrics")
async def get_segment_forecast_metrics(hours: int = Query(24, ge=1, le=MAX_METRIC_HOURS)):
    """Son `hours` saatin canlı doğruluğu (ufuk başına, örnek sayısıyla ağırlıklı) ve eğitimdeki backtest.

    jam_n / jam_mae_kmh / persistence_jam_mae_kmh: gerçek TKM sınıfı ≥ `jam_min_class` (4 Yoğun + 5 Çok Yoğun)
    olan bin'ler. Tanım 2026-12-21'de ≥ 3'ten ≥ 4'e değişti; o tarihten önceki satırlar ≥ 3'le yazıldı, aralık
    tarihi kapsıyorsa ikisi karışık toplanır (docs/ops.md "Segment tahmini").
    """
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    async with AsyncSessionLocal() as session:
        rows = (await session.execute(text(_METRICS_SQL), {"since": since})).mappings().all()
    horizons = []
    for r in rows:
        mae, pmae = r["mae_kmh"], r["persistence_mae_kmh"]
        horizons.append({
            "horizon_min": r["horizon_min"],
            "hours_evaluated": r["hours"],
            "n": int(r["n"] or 0),
            "mae_kmh": _round(mae),
            "class_acc": _round(r["class_acc"], 4),
            "macro_f1": _round(r["macro_f1"], 4),
            "persistence_mae_kmh": _round(pmae),
            "skill_vs_persistence": _round(1 - mae / pmae, 4) if mae is not None and pmae else None,
            "jam_n": int(r["jam_n"] or 0),
            "jam_mae_kmh": _round(r["jam_mae_kmh"]),
            "persistence_jam_mae_kmh": _round(r["persistence_jam_mae_kmh"]),
            "served": sorted(r["served"] or []),
            "model_versions": sorted(r["versions"] or []),
        })
    meta = await _meta() or {}
    return {"hours": hours, "since": since.isoformat(), "jam_min_class": JAM_MIN_CLASS, "horizons": horizons,
            "version": meta.get("version"), "backtest": meta.get("backtest")}
