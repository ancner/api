"""Persistence for routes; no commits (ADR-047)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api_platform.application.data_routes import DataRoute
from api_platform.application.data_types import DataActor
from api_platform.application.identity_tokens import StoredToken, TokenSession, TokenUser
from api_platform.domain.data_routes import RouteSpec, default_states
from api_platform.infrastructure.data_schema import data_routes, data_types
from api_platform.infrastructure.data_types import SqlDataTypeRepository
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import security_audit_events


def route_from(row: sa.RowMapping, models: int = 0) -> DataRoute:
    spec = RouteSpec(
        row["code"],
        row["name"],
        row["preset"],
        bool(row["has_status"]),
        bool(row["claimable"]),
        bool(row["editable"]),
        tuple(row["methods"]),
        {"edit": "members", **dict(row["access"])},  # routes saved before R2 lack ``edit``
        row["public_rate_limit"],
        dict(row["states"]) if row["states"] else default_states(),
        row["lease_seconds"],
    )
    return DataRoute(row["id"], spec, row["revision"], row["created_at"], row["updated_at"], models)


def route_values(value: DataRoute) -> dict[str, object]:
    spec = value.spec
    return {
        "name": spec.name,
        "preset": spec.preset,
        "has_status": spec.status,
        "claimable": spec.claimable,
        "editable": spec.editable,
        "methods": list(spec.methods),
        "access": spec.access,
        "public_rate_limit": spec.public_rate_limit,
        "states": spec.states,
        "lease_seconds": spec.lease_seconds,
        "revision": value.revision,
        "updated_at": value.updated_at,
    }


class SqlRouteRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work

    async def identity(
        self, actor: DataActor
    ) -> tuple[TokenUser | None, TokenSession | StoredToken | None]:
        return await SqlDataTypeRepository(self._work).identity(actor)

    async def list(self) -> list[DataRoute]:
        counts = (
            sa.select(data_types.c.route_id, sa.func.count().label("n"))
            .group_by(data_types.c.route_id)
            .subquery()
        )
        rows = (
            (
                await self._work.session.execute(
                    sa.select(data_routes, sa.func.coalesce(counts.c.n, 0).label("n"))
                    .outerjoin(counts, counts.c.route_id == data_routes.c.id)
                    .order_by(data_routes.c.created_at, data_routes.c.id)
                )
            )
            .mappings()
            .all()
        )
        return [route_from(row, int(row["n"])) for row in rows]

    async def get(self, identifier: UUID, *, exclusive: bool = False) -> DataRoute | None:
        query = sa.select(data_routes).where(data_routes.c.id == identifier)
        if exclusive:
            query = query.with_for_update()
        row = (await self._work.session.execute(query)).mappings().one_or_none()
        return None if row is None else route_from(row, await self.model_count(identifier))

    async def create(self, value: DataRoute, creator: UUID) -> bool:
        saved = await self._work.session.scalar(
            insert(data_routes)
            .values(
                id=value.id,
                code=value.spec.code,
                creator_id=creator,
                created_at=value.created_at,
                **route_values(value),
            )
            .on_conflict_do_nothing(index_elements=[data_routes.c.code])
            .returning(data_routes.c.id)
        )
        return saved is not None

    async def update(self, value: DataRoute, expected: int) -> bool:
        saved = await self._work.session.scalar(
            data_routes.update()
            .where(data_routes.c.id == value.id, data_routes.c.revision == expected)
            .values(**route_values(value))
            .returning(data_routes.c.id)
        )
        return saved is not None

    async def delete(self, identifier: UUID) -> None:
        await self._work.session.execute(data_routes.delete().where(data_routes.c.id == identifier))

    async def model_count(self, identifier: UUID) -> int:
        return int(
            await self._work.session.scalar(
                sa.select(sa.func.count()).where(data_types.c.route_id == identifier)
            )
            or 0
        )

    async def audit(
        self, actor: DataActor, action: str, target: UUID, details: dict[str, str], request_id: str
    ) -> None:
        from datetime import UTC, datetime

        await self._work.session.execute(
            security_audit_events.insert().values(
                id=uuid4(),
                actor_id=actor.user_id,
                actor_type="human",
                action=action,
                target_id=target,
                outcome="success",
                occurred_at=datetime.now(UTC),
                request_id=request_id,
                details=details,
            )
        )


class SqlRouteWork(SqlAlchemyUnitOfWork):
    @property
    def routes(self) -> SqlRouteRepository:
        return SqlRouteRepository(self)


@asynccontextmanager
async def route_work(sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[SqlRouteWork]:
    async with SqlRouteWork(sessions) as work:
        yield work
