"""IP attempts and canonical-identifier failed-login counters, all with bounded TTL."""

import hashlib
import ipaddress
from collections.abc import Awaitable
from typing import cast

from redis.exceptions import RedisError

from api_platform.infrastructure.refresh_limiter import (
    AuthenticationLimiterUnavailable,
    AuthenticationRateLimited,
    RedisRefreshLimiter,
)

_FAILED = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], 900) end
return count
"""


class RedisLoginLimiter(RedisRefreshLimiter):
    @staticmethod
    def username_key(username: str) -> str:
        return "api:auth:login:failure:" + hashlib.sha256(username.encode("ascii")).hexdigest()

    @staticmethod
    def ip_key(client_address: str) -> str:
        address = str(ipaddress.ip_address(client_address))
        return "api:auth:login:ip:" + hashlib.sha256(address.encode("ascii")).hexdigest()

    async def check_ip(self, client_address: str) -> None:
        try:
            key = self.ip_key(client_address)
        except ValueError:
            raise AuthenticationLimiterUnavailable from None
        await self._check(key, 30)

    async def check_username(self, username: str) -> None:
        try:
            count = await self._redis.get(self.username_key(username))
            failed = int(count) if count is not None else 0
        except (RedisError, ValueError):
            raise AuthenticationLimiterUnavailable from None
        if failed >= 5:
            raise AuthenticationRateLimited

    async def failed(self, username: str) -> None:
        try:
            await cast(Awaitable[int], self._redis.eval(_FAILED, 1, self.username_key(username)))
        except RedisError:
            raise AuthenticationLimiterUnavailable from None
