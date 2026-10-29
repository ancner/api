"""Record status, per-model settings and access context; no commits."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api_platform.application.data_states import (
    AccessContext,
    StateConflict,
    Status,
    StatusChange,
    TypeSettings,
)
from api_platform.application.data_types import DataActor
from api_platform.application.identity_tokens import StoredToken, TokenSession, TokenUser
from api_platform.infrastructure.claim_schema import data_claim_requests
from api_platform.infrastructure.data_schema import data_routes, data_types
from api_platform.infrastructure.data_types import SqlDataTypeRepository
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import security_audit_events
from api_platform.infrastructure.status_schema import (
    data_access_keys,
    data_record_states,
    data_type_settings,
)


def settings_from(
    type_id: UUID,
    row: sa.RowMapping | None,
    route: sa.RowMapping | None = None,
) -> TypeSettings:
    access = dict(route["access"]) if route is not None else {}
    inherited = {
        "inherited_submit": access.get("submit", "members"),
        "inherited_claim": access.get("claim", "members"),
        "inherited_read": access.get("read", "members"),
        "inherited_edit": access.get("edit", "members"),
        "route_methods": tuple(route["methods"]) if route is not None else (),
        "inherited_rate_limit": route["public_rate_limit"] if route is not None else None,
    }
    if row is None:
        return TypeSettings(type_id, **inherited)
    return TypeSettings(
        type_id,
        bool(row["allow_repeat_claim"]),
        row["default_order"],
        row["submit_access"],
        row["claim_access"],
        row["public_rate_limit"],
        row["public_user_id"],
        row["updated_at"],
        method_access=dict(row["method_access"] or {}),
        open_fields=list(row["open_fields"] or []),
        rate_rules=list(row["rate_rules"] or []),
        **inherited,
    )


class SqlStateRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work

    async def identity(
        self, actor: DataActor
    ) -> tuple[TokenUser | None, TokenSession | StoredToken | None]:
        return await SqlDataTypeRepository(self._work).identity(actor)

    async def type_exists(self, type_id: UUID) -> bool:
        return bool(
            await self._work.session.scalar(
                sa.select(sa.exists().where(data_types.c.id == type_id))
            )
        )

    async def type_by_code(self, code: str) -> UUID | None:
        return await self._work.session.scalar(
            sa.select(data_types.c.id).where(data_types.c.code == code)
        )

    async def settings(self, type_id: UUID, *, lock: bool = False) -> TypeSettings:
        query = sa.select(data_type_settings).where(data_type_settings.c.type_id == type_id)
        if lock:
            query = query.with_for_update()
        row = (await self._work.session.execute(query)).mappings().one_or_none()
        route = (
            (
                await self._work.session.execute(
                    sa.select(
                        data_routes.c.access,
                        data_routes.c.public_rate_limit,
                        data_routes.c.methods,
                    )
                    .join(data_types, data_types.c.route_id == data_routes.c.id)
                    .where(data_types.c.id == type_id)
                )
            )
            .mappings()
            .one_or_none()
        )
        return settings_from(type_id, row, route)

    async def save_settings(self, value: TypeSettings) -> None:
        values = {
            "allow_repeat_claim": value.allow_repeat_claim,
            "default_order": value.default_order,
            "submit_access": value.submit_access,
            "claim_access": value.claim_access,
            "public_rate_limit": value.public_rate_limit,
            "method_access": value.method_access,
            "open_fields": value.open_fields,
            "rate_rules": value.rate_rules,
            "public_user_id": value.public_user_id,
            "updated_at": value.updated_at,
        }
        statement = insert(data_type_settings).values(type_id=value.type_id, **values)
        await self._work.session.execute(
            statement.on_conflict_do_update(
                index_elements=[data_type_settings.c.type_id], set_=values
            )
        )

    async def access(self, actor: DataActor, type_id: UUID) -> AccessContext:
        session = self._work.session
        settings = await self.settings(type_id)
        bound: UUID | None = None
        if actor.token:
            bound = await session.scalar(
                sa.select(data_access_keys.c.type_id).where(
                    data_access_keys.c.token_id == actor.credential_id
                )
            )
        guest = bound is not None or bool(
            await session.scalar(
                sa.select(
                    sa.exists().where(data_access_keys.c.user_id == actor.user_id)
                    | sa.exists().where(data_type_settings.c.public_user_id == actor.user_id)
                )
            )
        )
        return AccessContext(settings, bound, guest)

    async def set_status(
        self,
        record_id: UUID,
        target: Status,
        allowed_from: frozenset[Status] | None,
        actor_id: UUID,
        now: datetime,
        subject: UUID | None,
    ) -> StatusChange | None:
        session = self._work.session
        row = (
            (
                await session.execute(
                    sa.select(data_record_states.c.type_id, data_record_states.c.status)
                    .where(data_record_states.c.record_id == record_id)
                    .with_for_update()
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        if subject is not None:
            # Only whoever claimed the record last may report on it; an earlier claimer whose
            # lease ran out (or who gave it back) must not touch the next claimer's work.
            latest = await session.scalar(
                sa.select(data_claim_requests.c.subject_id)
                .where(
                    data_claim_requests.c.record_id == record_id,
                    data_claim_requests.c.outcome == "allocated",
                )
                .order_by(data_claim_requests.c.created_at.desc(), data_claim_requests.c.id)
                .limit(1)
            )
            if latest != subject:
                return None
        previous: Status = row["status"]
        if allowed_from is not None and previous not in allowed_from:
            raise StateConflict()
        if previous != target:
            await session.execute(
                data_record_states.update()
                .where(data_record_states.c.record_id == record_id)
                .values(status=target, updated_at=now, updated_by=actor_id)
            )
        return StatusChange(record_id, row["type_id"], previous, target)

    async def audit(
        self, actor: DataActor, action: str, target: UUID, details: dict[str, str], request_id: str
    ) -> None:
        await self._work.session.execute(
            security_audit_events.insert().values(
                id=uuid4(),
                actor_id=actor.user_id,
                actor_type="machine" if actor.token or actor.public else "human",
                action=action,
                target_id=target,
                outcome="success",
                occurred_at=datetime.now(UTC),
                request_id=request_id,
                details=details,
            )
        )


class SqlStateWork(SqlAlchemyUnitOfWork):
    @property
    def states(self) -> SqlStateRepository:
        return SqlStateRepository(self)


@asynccontextmanager
async def state_work(
    sessions: async_sessionmaker[AsyncSession],
) -> AsyncIterator[SqlStateWork]:
    async with SqlStateWork(sessions) as work:
        yield work
