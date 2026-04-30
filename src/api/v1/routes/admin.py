"""Admin endpoint'leri — DB tablolarını listeler ve sayfalı/sıralı olarak sorgular."""
from __future__ import annotations

import asyncio
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from config.settings import get_settings
from src.infrastructure.database.connection import get_db
from src.infrastructure.database.models import (
    LocationDB,
    PredictionDB,
    SegmentGeometryDB,
    SegmentTrafficDB,
    TrafficMeasurementDB,
    TunnelSegmentDB,
    WeatherDB,
)

router = APIRouter(prefix="/admin", tags=["Admin"])
security = HTTPBearer()

TABLE_MAP: dict[str, Any] = {
    "traffic_locations": LocationDB,
    "traffic_measurements": TrafficMeasurementDB,
    "weather_data": WeatherDB,
    "predictions": PredictionDB,
    "segment_traffic": SegmentTrafficDB,
    "tunnel_segments": TunnelSegmentDB,
    "segment_geometry": SegmentGeometryDB,
}

TABLE_DISPLAY: dict[str, str] = {
    "traffic_locations": "Lokasyonlar",
    "traffic_measurements": "Trafik Ölçümleri",
    "weather_data": "Hava Durumu",
    "predictions": "Tahminler",
    "segment_traffic": "Segment Trafiği",
    "tunnel_segments": "Tünel Segmentleri",
    "segment_geometry": "Segment Geometrisi",
}


# ── Auth helpers ──────────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


def _make_token(username: str) -> str:
    settings = get_settings()
    payload = {
        "sub": username,
        "exp": datetime.now(timezone.utc) + timedelta(hours=8),
    }
    return jwt.encode(payload, settings.admin.jwt_secret, algorithm="HS256")


def _verify_token(credentials: HTTPAuthorizationCredentials = Depends(security)) -> str:
    settings = get_settings()
    try:
        payload = jwt.decode(
            credentials.credentials,
            settings.admin.jwt_secret,
            algorithms=["HS256"],
        )
        return payload["sub"]
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token süresi doldu")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Geçersiz token")


# ── Util ──────────────────────────────────────────────────────────────────────

def _serialize(val: Any) -> Any:
    if isinstance(val, datetime):
        return val.isoformat()
    return val


def _columns(model: Any) -> list[str]:
    return [col.name for col in model.__table__.columns]


def _default_sort(model: Any) -> str:
    pks = list(model.__table__.primary_key.columns)
    return pks[0].name if pks else _columns(model)[0]


# ── Routes ────────────────────────────────────────────────────────────────────

@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest) -> TokenResponse:
    settings = get_settings()
    ok_user = secrets.compare_digest(body.username, settings.admin.username)
    ok_pass = secrets.compare_digest(body.password, settings.admin.password)
    if not (ok_user and ok_pass):
        raise HTTPException(status_code=401, detail="Kullanıcı adı veya parola hatalı")
    return TokenResponse(access_token=_make_token(body.username))


@router.get("/tables", dependencies=[Depends(_verify_token)])
async def list_tables(session: AsyncSession = Depends(get_db)) -> list[dict]:
    async def _count(model: Any) -> int | None:
        try:
            if model is SegmentTrafficDB:
                return await session.scalar(
                    text("SELECT reltuples::bigint FROM pg_class WHERE relname = :t"),
                    {"t": model.__tablename__},
                )
            return await session.scalar(select(func.count()).select_from(model))
        except Exception:
            return None

    counts = await asyncio.gather(*[_count(m) for m in TABLE_MAP.values()])
    return [
        {
            "name": table_name,
            "display_name": TABLE_DISPLAY.get(table_name, table_name),
            "row_count": count,
            "columns": _columns(model),
        }
        for (table_name, model), count in zip(TABLE_MAP.items(), counts)
    ]


@router.get("/{table_name}", dependencies=[Depends(_verify_token)])
async def get_table_data(
    table_name: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    sort_col: Optional[str] = Query(default=None),
    sort_dir: str = Query(default="desc", pattern="^(asc|desc)$"),
    session: AsyncSession = Depends(get_db),
) -> dict:
    model = TABLE_MAP.get(table_name)
    if not model:
        raise HTTPException(status_code=404, detail=f"Tablo bulunamadı: {table_name}")

    cols = _columns(model)

    effective_sort = sort_col if (sort_col and sort_col in cols) else _default_sort(model)
    col_attr = getattr(model, effective_sort)
    order_expr = col_attr.desc() if sort_dir == "desc" else col_attr.asc()

    total: int = await session.scalar(select(func.count()).select_from(model)) or 0
    offset = (page - 1) * page_size

    stmt = select(model).order_by(order_expr).offset(offset).limit(page_size)
    result = await session.execute(stmt)

    rows = [
        {col: _serialize(getattr(row, col)) for col in cols}
        for row in result.scalars()
    ]

    return {
        "table": table_name,
        "columns": cols,
        "rows": rows,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, (total + page_size - 1) // page_size),
    }
