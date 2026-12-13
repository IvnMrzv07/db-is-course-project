"""Bounded search cache and recent query telemetry. Redis outages leave search available."""
from dataclasses import asdict
import hashlib
import json

from redis.asyncio import Redis
from redis.exceptions import RedisError

from search_service.application.dtos.full_text_query import FullTextQuery


GENERATION = 'cs:search:generation'
HISTORY = 'cs:search:recent'
CACHE_SECONDS = 25
HISTORY_LIMIT = 100
HISTORY_SECONDS = 24 * 3600


class RedisSearchState:
    def __init__(self, url: str):
        self.redis = Redis.from_url(url, decode_responses=True, socket_timeout=0.35, socket_connect_timeout=0.35)

    async def key(self, query: FullTextQuery) -> str | None:
        try:
            generation = await self.redis.get(GENERATION) or '0'
        except RedisError:
            return None
        encoded = json.dumps(asdict(query), ensure_ascii=False, sort_keys=True).encode()
        return f'cs:search:v1:{generation}:{hashlib.sha256(encoded).hexdigest()}'

    async def read(self, key: str) -> dict | None:
        try:
            value = await self.redis.get(key)
            return json.loads(value) if value else None
        except (RedisError, ValueError):
            return None

    async def write(self, key: str, result: dict) -> None:
        try:
            await self.redis.set(key, json.dumps(result, ensure_ascii=False), ex=CACHE_SECONDS)
        except RedisError:
            pass

    async def record(self, entry: dict) -> None:
        try:
            async with self.redis.pipeline() as pipeline:
                pipeline.lpush(HISTORY, json.dumps(entry, ensure_ascii=False))
                pipeline.ltrim(HISTORY, 0, HISTORY_LIMIT - 1)
                pipeline.expire(HISTORY, HISTORY_SECONDS)
                await pipeline.execute()
        except RedisError:
            pass

    async def recent(self) -> list[dict] | None:
        try:
            return [json.loads(value) for value in await self.redis.lrange(HISTORY, 0, HISTORY_LIMIT - 1)]
        except (RedisError, ValueError):
            return None

    async def invalidate(self) -> None:
        try:
            await self.redis.incr(GENERATION)
        except RedisError:
            pass

    async def clear(self) -> None:
        async with self.redis.pipeline() as pipeline:
            pipeline.incr(GENERATION)
            pipeline.delete(HISTORY)
            await pipeline.execute()

    async def close(self) -> None:
        await self.redis.aclose()
