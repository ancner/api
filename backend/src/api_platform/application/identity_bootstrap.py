"""Explicit one-time bootstrap use case. Persistence adapters never commit."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from api_platform.application.transactions import UnitOfWork
from api_platform.domain.identity import normalize_username


class BootstrapConflict(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Identity initialization is not available")


class BootstrapUnavailable(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Identity initialization configuration unavailable")


@dataclass(frozen=True)
class InitialAdministrator:
    id: UUID
    username: str
    display_name: str
    password_hash: str = field(repr=False)
    created_at: datetime


class PasswordCreation(Protocol):
    async def hash(self, password: str, username: str) -> str: ...


class BootstrapRepository(Protocol):
    async def lock_and_check_available(self) -> bool: ...
    async def add_administrator(self, administrator: InitialAdministrator) -> None: ...
    async def add_bootstrap_audit(self, target_id: UUID, occurred_at: datetime) -> None: ...
    async def mark_initialized(self, initialized_at: datetime) -> None: ...


class BootstrapWork(UnitOfWork, Protocol):
    @property
    def bootstrap(self) -> BootstrapRepository: ...


async def initialize_administrator(
    work_factory: Callable[[], BootstrapWork],
    passwords: PasswordCreation,
    *,
    username: str,
    display_name: str,
    password: str,
) -> UUID:
    canonical = normalize_username(username)
    if not 1 <= len(display_name) <= 100:
        raise ValueError("Invalid display name")
    # Native password computation finishes before acquiring the database guard.
    encoded = await passwords.hash(password, canonical)
    async with work_factory() as work:
        repository = work.bootstrap
        if not await repository.lock_and_check_available():
            raise BootstrapConflict
        now = datetime.now(UTC)
        administrator = InitialAdministrator(uuid4(), canonical, display_name, encoded, now)
        await repository.add_administrator(administrator)
        await repository.add_bootstrap_audit(administrator.id, now)
        await repository.mark_initialized(now)
        await work.commit()
    return administrator.id
