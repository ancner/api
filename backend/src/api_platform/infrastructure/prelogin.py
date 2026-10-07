"""Random, purpose-specific prelogin secrets; Redis holds only credential digests."""

import base64
import hashlib
import re
import secrets
from collections.abc import Awaitable
from typing import cast

from redis.asyncio import Redis
from redis.exceptions import RedisError

from api_platform.application.identity_login import PreloginContext
from api_platform.application.identity_sessions import AuthenticationCsrfFailed
from api_platform.infrastructure.refresh_limiter import AuthenticationLimiterUnavailable

_CONSUME = """
local expected = redis.call('GET', KEYS[1])
if expected and expected == ARGV[1] then
    if ARGV[2] == 'consume' then redis.call('DEL', KEYS[1]) end
    return 1
end
return 0
"""


def _digest(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        raise AuthenticationCsrfFailed
    decoded = base64.urlsafe_b64decode(value + "=")
    if base64.urlsafe_b64encode(decoded).decode().rstrip("=") != value:
        raise AuthenticationCsrfFailed
    return hashlib.sha256(value.encode("ascii")).hexdigest()


class RedisPreloginStore:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    @staticmethod
    def key(prelogin_token: str) -> str:
        return "api:auth:prelogin:" + _digest(prelogin_token)

    async def create(self) -> PreloginContext:
        context = PreloginContext(secrets.token_urlsafe(32), secrets.token_urlsafe(32))
        try:
            stored = await self._redis.set(
                self.key(context.prelogin_token),
                _digest(context.csrf_token),
                ex=300,
                nx=True,
            )
        except RedisError:
            raise AuthenticationLimiterUnavailable from None
        if not stored:
            raise AuthenticationLimiterUnavailable
        return context

    async def consume(self, prelogin_token: str, csrf_token: str) -> None:
        await self._verify(prelogin_token, csrf_token, "consume")

    async def validate(self, prelogin_token: str, csrf_token: str) -> None:
        await self._verify(prelogin_token, csrf_token, "validate")

    async def _verify(self, prelogin_token: str, csrf_token: str, mode: str) -> None:
        key, digest = self.key(prelogin_token), _digest(csrf_token)
        try:
            result = await cast(Awaitable[int], self._redis.eval(_CONSUME, 1, key, digest, mode))
        except RedisError:
            raise AuthenticationLimiterUnavailable from None
        if result != 1:
            raise AuthenticationCsrfFailed
