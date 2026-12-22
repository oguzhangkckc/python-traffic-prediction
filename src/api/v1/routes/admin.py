"""Admin endpoint'leri — DB tablolarını listeler ve sayfalı/sıralı olarak sorgular."""
from __future__ import annotations

import logging
import secrets
from datetime import date as date_type
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal, Optional

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from config.settings import get_settings
from src.data.preprocessors import holiday_calendar
from src.data.repositories.calendar_override_repository import CalendarOverrideRepository
from src.infrastructure.database.connection import get_db
from src.services.admin_credentials import disabled_detail, settings_problems
from src.infrastructure.database.models import (
    LocationDB,
    PredictionDB,
    SegmentGeometryDB,
    SegmentTrafficDB,
    TrafficMeasurementDB,
    TunnelSegmentDB,
    WeatherDB,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin", tags=["Admin"])
security = HTTPBearer()
DbSession = Annotated[AsyncSession, Depends(get_db)]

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


def _ensure_admin_enabled(settings) -> None:
    # Varsayılan JWT secret'la token taklit edilebilir: giriş kadar token doğrulaması da kapanır (Faz 7.4)
    problems = settings_problems(settings)
    if problems:
        raise HTTPException(status_code=503, detail=disabled_detail(problems))


def _verify_token(credentials: Annotated[HTTPAuthorizationCredentials, Depends(security)]) -> str:
    settings = get_settings()
    _ensure_admin_enabled(settings)
    try:
        payload = jwt.decode(
            credentials.credentials,
            settings.admin.jwt_secret,
            algorithms=["HS256"],
        )
        return payload["sub"]
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token süresi doldu") from None
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Geçersiz token") from None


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
    _ensure_admin_enabled(settings)
    ok_user = secrets.compare_digest(body.username, settings.admin.username)
    ok_pass = secrets.compare_digest(body.password, settings.admin.password)
    if not (ok_user and ok_pass):
        raise HTTPException(status_code=401, detail="Kullanıcı adı veya parola hatalı")
    return TokenResponse(access_token=_make_token(body.username))


@router.get("/tables", dependencies=[Depends(_verify_token)])
async def list_tables(session: DbSession) -> list[dict]:
    result = []
    for table_name, model in TABLE_MAP.items():
        try:
            if model is SegmentTrafficDB:
                count = await session.scalar(
                    text("SELECT approximate_row_count('segment_traffic')")
                )
            else:
                count = await session.scalar(select(func.count()).select_from(model))
        except Exception:
            count = None
        result.append({
            "name": table_name,
            "display_name": TABLE_DISPLAY.get(table_name, table_name),
            "row_count": count,
            "columns": _columns(model),
        })
    return result


class CalendarOverrideIn(BaseModel):
    date: date_type
    kind: Literal["holiday", "half_day", "workday"]
    note: Optional[str] = Field(default=None, max_length=500)


class CalendarOverrideOut(BaseModel):
    date: date_type
    kind: str
    note: Optional[str]
    created_at: Optional[datetime]
    package_name: Optional[str]


def _override_out(row: Any) -> CalendarOverrideOut:
    return CalendarOverrideOut(
        date=row.date,
        kind=row.kind,
        note=row.note,
        created_at=row.created_at,
        package_name=holiday_calendar.package_day_name(row.date),
    )


async def _refresh_overrides_after_write() -> None:
    # Yazma başarılı; yenileme düşerse saatlik yenileme yakalar, isteği hataya çevirmeyelim.
    try:
        await holiday_calendar.refresh_calendar_overrides()
    except Exception:
        logger.exception("Takvim istisnaları yazma sonrası yenilenemedi")


# /{table_name} catch-all'ından önce tanımlı olmalı.
@router.get("/calendar-overrides", dependencies=[Depends(_verify_token)])
async def list_calendar_overrides(session: DbSession) -> list[CalendarOverrideOut]:
    rows = await CalendarOverrideRepository(session).list_all()
    return [_override_out(r) for r in rows]


@router.post("/calendar-overrides", dependencies=[Depends(_verify_token)])
async def upsert_calendar_override(
    body: CalendarOverrideIn,
    session: DbSession,
) -> CalendarOverrideOut:
    note = body.note.strip() if body.note and body.note.strip() else None
    row = await CalendarOverrideRepository(session).upsert(body.date, body.kind, note)
    await _refresh_overrides_after_write()
    return _override_out(row)


@router.delete("/calendar-overrides/{day}", dependencies=[Depends(_verify_token)])
async def delete_calendar_override(day: date_type, session: DbSession) -> dict:
    if not await CalendarOverrideRepository(session).delete(day):
        raise HTTPException(status_code=404, detail=f"İstisna bulunamadı: {day.isoformat()}")
    await _refresh_overrides_after_write()
    return {"deleted": day.isoformat()}


@router.get("/{table_name}", dependencies=[Depends(_verify_token)])
async def get_table_data(
    table_name: str,
    session: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    sort_col: Optional[str] = Query(default=None),
    sort_dir: str = Query(default="desc", pattern="^(asc|desc)$"),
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
