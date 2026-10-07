"""Per-token 120/minute ceiling plus a 20-token burst bucket at two tokens/second."""

import hashlib
from collections.abc import Awaitable
from typing import cast
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from api_platform.application.identity_sessions import (
    AuthenticationLimiterUnavailable,
    AuthenticationRateLimited,
)

_CHECK = """
local clock = redis.call('TIME')
local now = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
local minute = math.floor(now / 60000)
local saved = redis.call('HMGET', KEYS[1], 'at', 'available', 'minute', 'count')
local at, available, window, count = now, 20, minute, 0
if saved[1] or saved[2] or saved[3] or saved[4] then
    at, available, window, count = tonumber(saved[1]), tonumber(saved[2]),
                                  tonumber(saved[3]), tonumber(saved[4])
    if not at or not available or not window or not count or
       available < 0 or available > 20 or count < 0 or count > 120 then return -1 end
end
available = math.min(20, available + math.max(0, now - at) * 0.002)
if window ~= minute then count = 0 end
local allowed = 0
if available >= 1 and count < 120 then
    available = available - 1
    count = count + 1
    allowed = 1
end
redis.call('HSET', KEYS[1], 'at', now, 'available', available, 'minute', minute, 'count', count)
redis.call('EXPIRE', KEYS[1], 120)
return allowed
"""


class RedisTokenLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    @staticmethod
    def key(token_id: UUID) -> str:
        return "api:auth:token:limit:" + hashlib.sha256(token_id.bytes).hexdigest()

    async def check(self, token_id: UUID) -> None:
        try:
            permitted = await cast(Awaitable[int], self._redis.eval(_CHECK, 1, self.key(token_id)))
        except RedisError:
            raise AuthenticationLimiterUnavailable from None
        if permitted == 0:
            raise AuthenticationRateLimited
        if permitted != 1:
            raise AuthenticationLimiterUnavailable
