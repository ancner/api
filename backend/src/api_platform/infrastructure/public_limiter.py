"""Per-model, per-client request limit for anonymous access (fixed one-minute window)."""

from api_platform.infrastructure.refresh_limiter import RedisRefreshLimiter


class RedisPublicLimiter(RedisRefreshLimiter):
    async def check(self, key: str, limit: int) -> None:
        await self._check(key, limit)
