"""Request limits for anonymous and access-key callers (fixed window, one minute by default)."""

from api_platform.infrastructure.refresh_limiter import RedisRefreshLimiter


class RedisPublicLimiter(RedisRefreshLimiter):
    async def check(self, key: str, limit: int, window: int = 60) -> None:
        await self._check(key, limit, window)
