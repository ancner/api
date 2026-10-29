"""Atomic bounded Redis counters; no raw client addresses in keys or errors."""

import hashlib
import ipaddress
from collections.abc import Awaitable
from typing import cast
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from api_platform.application.identity_sessions import (
    AuthenticationLimiterUnavailable as AuthenticationLimiterUnavailable,
)
from api_platform.application.identity_sessions import (
    AuthenticationRateLimited as AuthenticationRateLimited,
)

_CHECK = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]) or 60) end
if count > tonumber(ARGV[1]) then return 0 end
return 1
"""


class RedisRefreshLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    @staticmethod
    def keys(session_id: UUID, client_address: str) -> tuple[str, str]:
        # The HTTP adapter must supply the actual peer or a separately trusted proxy result.
        address = str(ipaddress.ip_address(client_address))
        session_digest = hashlib.sha256(session_id.bytes).hexdigest()
        address_digest = hashlib.sha256(address.encode("ascii")).hexdigest()
        return (
            f"api:auth:refresh:session:{session_digest}",
            f"api:auth:refresh:ip:{address_digest}",
        )

    async def _check(self, key: str, limit: int, window: int = 60) -> None:
        try:
            # Redis' inherited annotation includes its sync implementation; this client is async.
            permitted = await cast(Awaitable[int], self._redis.eval(_CHECK, 1, key, limit, window))
        except RedisError:
            raise AuthenticationLimiterUnavailable from None
        if permitted != 1:
            raise AuthenticationRateLimited

    async def check_ip(self, client_address: str) -> None:
        try:
            key = self.keys(UUID(int=0), client_address)[1]
        except ValueError:
            raise AuthenticationLimiterUnavailable from None
        await self._check(key, 120)

    async def check_session(self, session_id: UUID) -> None:
        await self._check(self.keys(session_id, "::1")[0], 30)
