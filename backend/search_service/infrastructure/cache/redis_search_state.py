"""Bounded search cache and recent query telemetry. Redis outages leave search available.

Cached results live 10 minutes: freshness comes from `cs:search:generation`, which every successful indexing
bumps, so the TTL only bounds memory and the staleness after a failed bump. Under a stream of edits the bumps
are coalesced to at most one per second (a Redis `SET NX PX` window shared by every search worker); a bump that
falls inside the window is not lost: it is flushed once when the window closes (trailing edge).
"""
import asyncio
from dataclasses import asdict
import hashlib
import json

from redis.asyncio import Redis
from contracts.resilience import Breaker
from redis.exceptions import RedisError

from search_service.application.dtos.full_text_query import FullTextQuery


GENERATION = 'cs:search:generation'
GENERATION_WINDOW = 'cs:search:generation:window'
GENERATION_PENDING = 'cs:search:generation:pending'
HISTORY = 'cs:search:recent'
CACHE_SECONDS = 600
COALESCE_MS = 1000
HISTORY_LIMIT = 100
HISTORY_SECONDS = 24 * 3600
# v2: keys hash QueryNormalizationPolicy v2 terms (NFKC, casefold, any-script sorting, light stemming).
KEY_PREFIX = 'cs:search:v2'
# Last stored result per query, independent of the index generation: served (marked stale) only while
# Elasticsearch is unavailable.
LAST_KNOWN_PREFIX = KEY_PREFIX + ':last'
LAST_KNOWN_SECONDS = 24 * 3600


def cache_digest(query: FullTextQuery) -> str:
    material = {**asdict(query), 'q': query.cache_terms()}
    return hashlib.sha256(json.dumps(material, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class RedisSearchState:
    def __init__(self, url: str):
        self.breaker = Breaker('redis')
        self.redis = Redis.from_url(url, decode_responses=True, socket_timeout=0.35, socket_connect_timeout=0.35)
        self._trailing: asyncio.Task | None = None

    async def key(self, query: FullTextQuery) -> str | None:
        try:
            generation = await self.breaker.call(lambda: self.redis.get(GENERATION), RedisError) or '0'
        except RedisError:
            return None
        return f'{KEY_PREFIX}:{generation}:{cache_digest(query)}'

    async def read(self, key: str) -> dict | None:
        try:
            value = await self.redis.get(key)
            return json.loads(value) if value else None
        except (RedisError, ValueError):
            return None

    async def write(self, key: str, result: dict) -> None:
        try:
            value = json.dumps(result, ensure_ascii=False)
            async with self.redis.pipeline() as pipeline:
                pipeline.set(key, value, ex=CACHE_SECONDS)
                pipeline.set(f'{LAST_KNOWN_PREFIX}:{key.rsplit(":", 1)[-1]}', value, ex=LAST_KNOWN_SECONDS)
                await pipeline.execute()
        except RedisError:
            pass

    async def last_known(self, query: FullTextQuery) -> dict | None:
        if self.breaker.state == 'open':
            return None
        try:
            value = await self.redis.get(f'{LAST_KNOWN_PREFIX}:{cache_digest(query)}')
            return json.loads(value) if value else None
        except (RedisError, ValueError):
            return None

    async def record(self, entry: dict) -> None:
        if self.breaker.state != 'closed':
            return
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
            items = await self.breaker.call(lambda: self.redis.lrange(HISTORY, 0, HISTORY_LIMIT - 1), RedisError)
            return [json.loads(value) for value in items]
        except (RedisError, ValueError):
            return None

    async def invalidate(self) -> None:
        """Leading-edge bump at most once per COALESCE_MS; bumps inside the window collapse into one trailing bump."""
        try:
            if await self.redis.set(GENERATION_WINDOW, '1', nx=True, px=COALESCE_MS):
                await self.redis.incr(GENERATION)
                return
            await self.redis.set(GENERATION_PENDING, '1', px=10 * COALESCE_MS)
            remaining = await self.redis.pttl(GENERATION_WINDOW)
        except RedisError:
            return
        if self._trailing is None or self._trailing.done():
            # A small margin: the event loop may wake a timer up to one clock tick (~15 ms on Windows) early.
            self._trailing = asyncio.create_task(self._flush(max(remaining, 1) / 1000 + 0.02))

    async def _flush(self, delay: float) -> None:
        await asyncio.sleep(delay)
        try:
            pending = await self.redis.getdel(GENERATION_PENDING)
        except RedisError:
            return
        self._trailing = None
        if pending:
            await self.invalidate()  # opens the next window, or re-arms if another worker just opened it

    async def clear(self) -> None:
        async with self.redis.pipeline() as pipeline:
            pipeline.incr(GENERATION)
            pipeline.delete(HISTORY)
            await pipeline.execute()

    async def close(self) -> None:
        while self._trailing and not self._trailing.done():
            await self._trailing  # a pending bump must not be lost on shutdown (the flush may re-arm once)
        await self.redis.aclose()
