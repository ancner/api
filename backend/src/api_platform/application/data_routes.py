"""Route configuration use cases: managers define routes, bind methods and set access (ADR-047)."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from api_platform.application.data_types import DataActor, DataIdentityRepository, authorize
from api_platform.application.identity_tokens import IdentityForbidden, IdentityNotFound
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.data_routes import RouteSpec, validate_route
from api_platform.domain.data_rules import DataValidationError


class RouteConflict(ValueError):
    """A route change that cannot be applied: duplicate code, stale revision, or still in use."""

    def __init__(self, code: str = "DATA_ROUTE_CONFLICT") -> None:
        self.code = code
        super().__init__("Route conflict")


@dataclass(frozen=True)
class DataRoute:
    id: UUID
    spec: RouteSpec
    revision: int
    created_at: datetime
    updated_at: datetime
    # How many models sit under the route; informational, never part of a comparison.
    models: int = field(default=0, compare=False)


class RouteRepository(DataIdentityRepository, Protocol):
    async def list(self) -> list[DataRoute]: ...
    async def get(self, identifier: UUID, *, exclusive: bool = False) -> DataRoute | None: ...
    async def create(self, value: DataRoute, creator: UUID) -> bool: ...
    async def update(self, value: DataRoute, expected: int) -> bool: ...
    async def delete(self, identifier: UUID) -> None: ...
    async def model_count(self, identifier: UUID) -> int: ...
    async def audit(
        self, actor: DataActor, action: str, target: UUID, details: dict[str, str], request_id: str
    ) -> None: ...


class RouteWork(UnitOfWork, Protocol):
    @property
    def routes(self) -> RouteRepository: ...


RouteFactory = Callable[[], AbstractAsyncContextManager[RouteWork]]

# The built-in route cannot be removed: older clients and every pre-routes model rely on it.
BUILTIN_CODE = "open"


class RouteService:
    def __init__(self, factory: RouteFactory) -> None:
        self._factory = factory

    async def list(self, actor: DataActor) -> list[DataRoute]:
        async with self._factory() as work:
            await authorize(work.routes, actor, manage=False)
            return await work.routes.list()

    async def get(self, actor: DataActor, identifier: UUID) -> DataRoute:
        async with self._factory() as work:
            await authorize(work.routes, actor, manage=False)
            value = await work.routes.get(identifier)
            if value is None:
                raise IdentityNotFound()
            return value

    async def create(self, actor: DataActor, spec: RouteSpec, request_id: str) -> DataRoute:
        validate_route(spec)
        now = datetime.now(UTC)
        value = DataRoute(uuid4(), spec, 1, now, now)
        async with self._factory() as work:
            await authorize(work.routes, actor, manage=True)
            if not await work.routes.create(value, actor.user_id):
                raise RouteConflict()
            await work.routes.audit(
                actor, "data.route.create", value.id, {"code": spec.code}, request_id
            )
            await work.commit()
        return value

    async def update(
        self,
        actor: DataActor,
        identifier: UUID,
        expected: int,
        spec: RouteSpec,
        request_id: str,
    ) -> DataRoute:
        validate_route(spec)
        async with self._factory() as work:
            await authorize(work.routes, actor, manage=True)
            current = await work.routes.get(identifier, exclusive=True)
            if current is None:
                raise IdentityNotFound()
            if current.revision != expected or current.spec.code != spec.code:
                raise RouteConflict()  # the code is the public address: it never changes
            value = replace(current, spec=spec, revision=expected + 1, updated_at=datetime.now(UTC))
            if not await work.routes.update(value, expected):
                raise RouteConflict()
            await work.routes.audit(
                actor, "data.route.update", value.id, {"code": spec.code}, request_id
            )
            await work.commit()
        return value

    async def delete(self, actor: DataActor, identifier: UUID, request_id: str) -> None:
        async with self._factory() as work:
            await authorize(work.routes, actor, manage=True)
            current = await work.routes.get(identifier, exclusive=True)
            if current is None:
                raise IdentityNotFound()
            if current.spec.code == BUILTIN_CODE:
                raise IdentityForbidden()
            if await work.routes.model_count(identifier):
                raise RouteConflict("DATA_ROUTE_NOT_EMPTY")
            await work.routes.delete(identifier)
            await work.routes.audit(
                actor, "data.route.delete", identifier, {"code": current.spec.code}, request_id
            )
            await work.commit()


__all__ = ["BUILTIN_CODE", "DataRoute", "DataValidationError", "RouteConflict", "RouteService"]
