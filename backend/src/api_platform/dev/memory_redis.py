"""In-process stand-in for the few Redis commands the platform uses (development only).

It recognises the four Lua scripts by their shape and re-implements them in Python so a
developer does not need a Redis server. Production always uses a real Redis.
"""

import time


class MemoryRedis:
    def __init__(self) -> None:
        self._values: dict[str, str] = {}
        self._expires: dict[str, float] = {}

    def _alive(self, key: str) -> bool:
        deadline = self._expires.get(key)
        if deadline is not None and deadline <= time.monotonic():
            self._values.pop(key, None)
            self._expires.pop(key, None)
        return key in self._values

    async def get(self, key: str) -> str | None:
        return self._values[key] if self._alive(key) else None

    async def set(
        self, key: str, value: str, ex: int | None = None, nx: bool = False
    ) -> bool | None:
        if nx and self._alive(key):
            return None
        self._values[key] = value
        if ex is not None:
            self._expires[key] = time.monotonic() + ex
        else:
            self._expires.pop(key, None)
        return True

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if self._alive(key):
                removed += 1
            self._values.pop(key, None)
            self._expires.pop(key, None)
        return removed

    def _incr(self, key: str, ttl: int) -> int:
        count = int(self._values[key]) + 1 if self._alive(key) else 1
        self._values[key] = str(count)
        if count == 1:
            self._expires[key] = time.monotonic() + ttl
        return count

    async def eval(self, script: str, numkeys: int, *args: object) -> int:
        key = str(args[0])
        if "'TIME'" in script:  # token bucket: development does not throttle API tokens
            return 1
        if "expected" in script:  # prelogin consume / validate
            digest, mode = str(args[1]), str(args[2])
            if self._alive(key) and self._values[key] == digest:
                if mode == "consume":
                    await self.delete(key)
                return 1
            return 0
        if "tonumber(ARGV[1])" in script:  # fixed-window limiter
            window = int(str(args[2])) if len(args) > 2 else 60
            return 0 if self._incr(key, window) > int(str(args[1])) else 1
        return self._incr(key, 900)  # failed-login counter

    async def aclose(self) -> None:
        self._values.clear()
        self._expires.clear()
