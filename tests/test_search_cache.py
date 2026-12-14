"""Step 7: Redis search cache lives 10 minutes; generation bumps are coalesced to one per window with a trailing bump."""
import asyncio
import time

import pytest

from search_service.infrastructure.cache import redis_search_state
from search_service.infrastructure.cache.redis_search_state import (CACHE_SECONDS, GENERATION, GENERATION_PENDING,
                                                                     GENERATION_WINDOW, RedisSearchState)


class FakeRedis:
    """The subset of redis.asyncio used by invalidate(): SET NX PX, INCR, PTTL, GETDEL with real expiry."""

    def __init__(self):
        self.values, self.expires = {}, {}

    def _alive(self, key):
        if key in self.expires and time.monotonic() >= self.expires[key]:
            self.values.pop(key, None)
            self.expires.pop(key, None)
        return key in self.values

    async def set(self, key, value, nx=False, px=None, ex=None):
        if nx and self._alive(key):
            return None
        self.values[key] = value
        if px:
            self.expires[key] = time.monotonic() + px / 1000
        return True

    async def incr(self, key):
        self.values[key] = int(self.values.get(key, 0)) + 1
        return self.values[key]

    async def pttl(self, key):
        return int((self.expires[key] - time.monotonic()) * 1000) if self._alive(key) and key in self.expires else -2

    async def getdel(self, key):
        return self.values.pop(key, None) if self._alive(key) else None

    async def aclose(self):
        pass


def state(monkeypatch, window_ms=60):
    monkeypatch.setattr(redis_search_state, 'COALESCE_MS', window_ms)
    cache = RedisSearchState('redis://unused:6379/0')
    cache.redis = FakeRedis()
    return cache


def test_cache_lives_ten_minutes():
    assert CACHE_SECONDS == 600


def test_burst_of_invalidations_bumps_once_then_once_more_after_the_window(monkeypatch):
    async def scenario():
        cache = state(monkeypatch)
        for _ in range(50):  # a stream of edits inside one window
            await cache.invalidate()
        assert cache.redis.values[GENERATION] == 1  # leading bump only
        assert cache.redis.values.get(GENERATION_PENDING) == '1'
        await asyncio.sleep(0.15)
        assert cache.redis.values[GENERATION] == 2  # one trailing bump: the last edit is not lost
        assert GENERATION_PENDING not in cache.redis.values
        await asyncio.sleep(0.1)
        assert cache.redis.values[GENERATION] == 2  # nothing pending -> no extra bump
        await cache.close()
    asyncio.run(scenario())


def test_isolated_invalidations_bump_immediately(monkeypatch):
    async def scenario():
        cache = state(monkeypatch, window_ms=30)
        await cache.invalidate()
        await asyncio.sleep(0.05)
        await cache.invalidate()
        assert cache.redis.values[GENERATION] == 2 and cache._trailing is None
    asyncio.run(scenario())


def test_a_window_held_by_another_worker_still_leads_to_a_bump(monkeypatch):
    async def scenario():
        other, cache = state(monkeypatch), state(monkeypatch)
        cache.redis = other.redis  # two search workers share one Redis
        await other.invalidate()
        await cache.invalidate()  # inside the other worker's window
        assert cache.redis.values[GENERATION] == 1
        await cache.close()  # shutdown waits for the trailing bump
        assert cache.redis.values[GENERATION] == 2 and GENERATION_WINDOW in cache.redis.values
    asyncio.run(scenario())


def test_redis_outage_never_raises(monkeypatch):
    from redis.exceptions import ConnectionError as RedisConnectionError

    async def broken(*args, **kwargs):
        raise RedisConnectionError('down')

    async def scenario():
        cache = state(monkeypatch)
        cache.redis.set = broken
        await cache.invalidate()
        assert cache._trailing is None
    asyncio.run(scenario())
