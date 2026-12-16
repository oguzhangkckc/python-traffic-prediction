"""Job sağlık kaydı: her job çalışmasının sonucunu Redis'e yazar.

  job:last_ok:{name}   {"at": ISO, "duration_s": float}
  job:last_err:{name}  {"at": ISO, "duration_s": float, "error": str}
  worker:started_at    ISO — hiç başarı kaydı olmayan job'ların sessizlik hesabı için

Job, başarısızlığı exception fırlatarak ya da açıkça False dönerek bildirir.
"""

from __future__ import annotations

import functools
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

LAST_OK_KEY = "job:last_ok:{}"
LAST_ERR_KEY = "job:last_err:{}"
WORKER_STARTED_KEY = "worker:started_at"
# En seyrek job haftalık (max_silence 8 gün); kayıt bunun iki katından uzun yaşamalı.
HEARTBEAT_TTL_SECONDS = 30 * 24 * 3600
_MAX_ERROR_CHARS = 300


async def _default_redis() -> Any:
    from src.infrastructure.cache.redis_manager import get_redis

    return await get_redis()


redis_getter: Callable[[], Awaitable[Any]] = _default_redis


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def record_job_result(
    redis: Any,
    name: str,
    ok: bool,
    duration_s: float,
    error: str | None = None,
    now: datetime | None = None,
) -> None:
    payload: dict[str, Any] = {"at": (now or _now()).isoformat(), "duration_s": round(duration_s, 2)}
    if ok:
        await redis.set(LAST_OK_KEY.format(name), json.dumps(payload), ex=HEARTBEAT_TTL_SECONDS)
    else:
        payload["error"] = (error or "")[:_MAX_ERROR_CHARS]
        await redis.set(LAST_ERR_KEY.format(name), json.dumps(payload), ex=HEARTBEAT_TTL_SECONDS)


async def _safe_record(name: str, ok: bool, duration_s: float, error: str | None) -> None:
    try:
        await record_job_result(await redis_getter(), name, ok, duration_s, error)
    except Exception as exc:
        logger.warning("heartbeat yazılamadı (%s): %s", name, type(exc).__name__)


def with_heartbeat(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    name = fn.__name__

    # wraps zorunlu: ARQ job ve cron adını __qualname__'den türetir; ad değişirse
    # cron kayıtları ve Redis'teki job kimlikleri değişir.
    @functools.wraps(fn)
    async def wrapper(ctx: dict, *args: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        try:
            result = await fn(ctx, *args, **kwargs)
        except Exception as exc:
            await _safe_record(name, False, time.monotonic() - started, f"{type(exc).__name__}: {exc}")
            raise
        ok = result is not False
        await _safe_record(
            name, ok, time.monotonic() - started, None if ok else "job başarısızlık bildirdi (False)"
        )
        return result

    return wrapper


async def mark_worker_started(redis: Any, now: datetime | None = None) -> None:
    await redis.set(WORKER_STARTED_KEY, (now or _now()).isoformat(), ex=HEARTBEAT_TTL_SECONDS)


def _parse_at(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(json.loads(raw)["at"])
    except (ValueError, KeyError, TypeError):
        return None


async def read_heartbeats(
    redis: Any, names: list[str]
) -> dict[str, tuple[datetime | None, datetime | None]]:
    """name → (son başarı, son hata)."""
    if not names:
        return {}
    ok_raw = await redis.mget([LAST_OK_KEY.format(n) for n in names])
    err_raw = await redis.mget([LAST_ERR_KEY.format(n) for n in names])
    return {
        n: (_parse_at(ok), _parse_at(err)) for n, ok, err in zip(names, ok_raw, err_raw, strict=True)
    }


async def read_worker_started(redis: Any) -> datetime | None:
    raw = await redis.get(WORKER_STARTED_KEY)
    try:
        return datetime.fromisoformat(raw) if raw else None
    except ValueError:
        return None
