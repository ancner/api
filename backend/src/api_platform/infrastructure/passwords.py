"""Argon2id adapter and cancellation-safe bounded thread admission."""

import asyncio
import hashlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from importlib.resources import files
from typing import TypeVar

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from api_platform.domain.identity import validate_password

T = TypeVar("T")
RESOURCE_SHA256 = "68782d6a4a19a4768d5f15dd66bd534e7a33055cc755411e33f16d18c50fdcce"


class PasswordCapacityError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Password computation unavailable")


class PasswordWorker:
    """One per process/event loop. Admission survives cancellation of the caller."""

    def __init__(self, *, running: int = 2, waiting: int = 8, wait_seconds: float = 2) -> None:
        if running < 1 or waiting < 0 or wait_seconds <= 0:
            raise ValueError("Invalid password computation budget")
        self._executor = ThreadPoolExecutor(max_workers=running, thread_name_prefix="password")
        self._slots = asyncio.Semaphore(running)
        self._limit = running + waiting
        self._admitted = 0
        self._timeout = wait_seconds
        self._closed = False

    async def run(self, operation: Callable[[], T]) -> T:
        if self._closed or self._admitted >= self._limit:
            raise PasswordCapacityError
        self._admitted += 1
        try:
            await asyncio.wait_for(self._slots.acquire(), timeout=self._timeout)
        except BaseException as error:
            self._admitted -= 1
            if isinstance(error, TimeoutError):
                raise PasswordCapacityError from None
            raise
        try:
            if self._closed:
                raise PasswordCapacityError
            future = asyncio.get_running_loop().run_in_executor(self._executor, operation)
        except BaseException:
            self._slots.release()
            self._admitted -= 1
            raise

        def finished(completed: asyncio.Future[T]) -> None:
            # Consume exceptions even if the caller disconnected; don't log secret-bearing errors.
            if not completed.cancelled():
                completed.exception()
            self._slots.release()
            self._admitted -= 1

        future.add_done_callback(finished)
        return await asyncio.shield(future)

    async def aclose(self) -> None:
        self._closed = True
        # Shutdown may block while native hashes finish, so keep it off the event loop too.
        await asyncio.to_thread(self._executor.shutdown, wait=True, cancel_futures=False)


class Argon2Passwords:
    def __init__(self, worker: PasswordWorker) -> None:
        resource = files("api_platform.infrastructure").joinpath(
            "security_data/common-passwords.txt"
        )
        content = resource.read_bytes()
        if hashlib.sha256(content).hexdigest() != RESOURCE_SHA256:
            raise RuntimeError("Password policy resource integrity failure")
        self._blocked = frozenset(line.casefold() for line in content.decode("utf-8").splitlines())
        self._hasher = PasswordHasher(
            type=Type.ID, memory_cost=19456, time_cost=2, parallelism=1, hash_len=32, salt_len=16
        )
        self._worker = worker

    async def hash(self, password: str, username: str) -> str:
        validate_password(password, username, self._blocked)
        return await self._worker.run(lambda: self._hasher.hash(password))

    async def verify(self, password: str, encoded: str) -> bool:
        if not 15 <= len(password) <= 128:
            return False

        def verify() -> bool:
            try:
                return self._hasher.verify(encoded, password)
            except (InvalidHashError, VerifyMismatchError, VerificationError):
                return False

        return await self._worker.run(verify)

    def needs_rehash(self, encoded: str) -> bool:
        return self._hasher.check_needs_rehash(encoded)

    async def rehash(self, password: str) -> str:
        # A verified existing password is not a new-password policy submission.
        if not 15 <= len(password) <= 128:
            raise ValueError("Invalid password length")
        return await self._worker.run(lambda: self._hasher.hash(password))
