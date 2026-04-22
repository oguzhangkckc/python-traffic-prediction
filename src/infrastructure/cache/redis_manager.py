"""
Redis cache yöneticisi.
Tahmin sonuçlarını önbelleğe alır — API çok hızlı yanıt verir.
"""

from __future__ import annotations

import json
from typing import Any, Optional

import redis.asyncio as aioredis

from config.settings import get_settings

settings = get_settings()

# ─── Redis Client Singleton ───────────────────────────────────────────────────
_redis_client: Optional[aioredis.Redis] = None  # type: ignore[type-arg]


async def get_redis() -> aioredis.Redis:  # type: ignore[type-arg]
    """Redis client singleton. İlk çağrıda bağlantı kurar."""
    global _redis_client
    if _redis_client is None:
        _redis_client = aioredis.from_url(
            settings.redis.url,
            encoding="utf-8",
            decode_responses=True,
            socket_timeout=5,
            socket_connect_timeout=5,
        )
    return _redis_client


async def close_redis() -> None:
    """Uygulama kapanırken bağlantıyı temizle."""
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
        _redis_client = None


# ─── Cache Manager ────────────────────────────────────────────────────────────
class CacheManager:
    """
    Redis üzerinde basit key-value cache.
    Tahmin sonuçları burada saklanır — DB'ye her request gitmez.

    Key formatı: "prediction:{location_code}:{horizon_hours}h"
    """

    def __init__(self, redis: aioredis.Redis, default_ttl: int = 300) -> None:  # type: ignore[type-arg]
        self._redis = redis
        self._default_ttl = default_ttl

    async def get(self, key: str) -> Optional[Any]:
        """Cache'den veri oku. Yoksa None döner."""
        raw = await self._redis.get(key)
        if raw is None:
            return None
        return json.loads(raw)

    async def set(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        """Cache'e veri yaz. TTL saniye cinsindendir."""
        await self._redis.setex(
            name=key,
            time=ttl or self._default_ttl,
            value=json.dumps(value, default=str),
        )

    async def delete(self, key: str) -> None:
        """Cache'den veri sil."""
        await self._redis.delete(key)

    async def invalidate_predictions(self, location_code: str) -> None:
        """Bir lokasyona ait tüm tahmin cache'ini temizle."""
        pattern = f"prediction:{location_code}:*"
        keys = await self._redis.keys(pattern)
        if keys:
            await self._redis.delete(*keys)

    @staticmethod
    def prediction_key(location_code: str, horizon_hours: int) -> str:
        """Tahmin cache key'i üret."""
        return f"prediction:{location_code}:{horizon_hours}h"

    @staticmethod
    def weather_key(location_code: str, date_str: str) -> str:
        """Hava durumu cache key'i üret."""
        return f"weather:{location_code}:{date_str}"


async def get_cache_manager() -> CacheManager:
    """FastAPI Depends() için cache manager factory."""
    redis = await get_redis()
    return CacheManager(redis, default_ttl=settings.redis.cache_ttl_seconds)


async def check_redis_connection() -> bool:
    """Sağlık kontrolü için Redis bağlantısını test et."""
    try:
        r = await get_redis()
        await r.ping()
        return True
    except Exception:
        return False
