import asyncio
from time import monotonic
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from test_prelogin import isolated_redis as isolated_redis

from api_platform.application.identity_sessions import (
    AuthenticationLimiterUnavailable,
    AuthenticationRateLimited,
)
from api_platform.infrastructure.token_limiter import RedisTokenLimiter

pytestmark = pytest.mark.integration


async def test_real_atomic_burst_and_bounded_ttl(isolated_redis: Redis) -> None:
    limiter, identifier = RedisTokenLimiter(isolated_redis), uuid4()
    key = limiter.key(identifier)
    try:
        started = monotonic()
        results = await asyncio.gather(
            *(limiter.check(identifier) for _ in range(40)), return_exceptions=True
        )
        elapsed = monotonic() - started
        permitted = sum(result is None for result in results)
        assert 20 <= permitted <= 20 + int(elapsed * 2)
        assert any(isinstance(result, AuthenticationRateLimited) for result in results)
        assert 0 < await isolated_redis.ttl(key) <= 120
        assert str(identifier) not in key
    finally:
        await isolated_redis.delete(key)


async def test_real_refill_and_minute_ceiling_and_corruption(isolated_redis: Redis) -> None:
    limiter, identifier = RedisTokenLimiter(isolated_redis), uuid4()
    key = limiter.key(identifier)
    try:
        seconds, micros = await isolated_redis.time()
        at = seconds * 1000 + micros // 1000
        await isolated_redis.hset(
            key, mapping={"at": at - 1000, "available": 0, "minute": at // 60000, "count": 0}
        )
        await limiter.check(identifier)
        available = float(await isolated_redis.hget(key, "available"))
        assert 1 <= available < 3
        # Prepare the next call against the real server's current fixed minute.
        seconds, micros = await isolated_redis.time()
        at = seconds * 1000 + micros // 1000
        await isolated_redis.hset(
            key, mapping={"at": at, "available": 20, "minute": at // 60000, "count": 120}
        )
        with pytest.raises(AuthenticationRateLimited):
            await limiter.check(identifier)
        await isolated_redis.hset(key, mapping={"available": 99})
        with pytest.raises(AuthenticationLimiterUnavailable):
            await limiter.check(identifier)
    finally:
        await isolated_redis.delete(key)
