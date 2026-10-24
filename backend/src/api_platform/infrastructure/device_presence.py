"""Short shared identity locks and a single-row PostgreSQL telemetry UPSERT."""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from api_platform.application.device_presence import HeartbeatActor, PresenceFact
from api_platform.application.identity_tokens import (
    ActorReference,
    StoredToken,
    TokenSession,
    TokenUser,
)
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import (
    api_tokens,
    auth_sessions,
    device_presence,
    devices,
    users,
)
from api_platform.infrastructure.identity_tokens import SqlTokenRepository


class SqlPresenceRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work

    async def identity(
        self, actor: HeartbeatActor | ActorReference
    ) -> tuple[TokenUser | None, StoredToken | TokenSession | None]:
        session = self._work.session
        await session.execute(
            sa.select(users.c.id).where(users.c.id == actor.user_id).with_for_update(read=True)
        )
        machine = isinstance(actor, HeartbeatActor)
        table = api_tokens if machine else auth_sessions
        key = actor.secret.id if isinstance(actor, HeartbeatActor) else actor.session_id
        await session.execute(
            sa.select(table.c.id).where(table.c.id == key).with_for_update(read=True)
        )
        repository = SqlTokenRepository(session)
        user = await repository.user(actor.user_id)
        credential = await (repository.token(key) if machine else repository.session(key))
        return user, credential

    async def now(self) -> datetime:
        value = await self._work.session.scalar(
            sa.select(sa.func.clock_timestamp(type_=sa.DateTime(timezone=True)))
        )
        assert isinstance(value, datetime)
        return value

    async def heartbeat(self, device_id: UUID, epoch: int, now: datetime) -> datetime:
        statement = insert(device_presence).values(
            device_id=device_id, auth_epoch=epoch, last_heartbeat_at=now
        )
        value = await self._work.session.scalar(
            statement.on_conflict_do_update(
                index_elements=[device_presence.c.device_id],
                set_={
                    "auth_epoch": statement.excluded.auth_epoch,
                    "last_heartbeat_at": sa.case(
                        (
                            device_presence.c.auth_epoch == statement.excluded.auth_epoch,
                            sa.func.greatest(
                                device_presence.c.last_heartbeat_at,
                                statement.excluded.last_heartbeat_at,
                            ),
                        ),
                        else_=statement.excluded.last_heartbeat_at,
                    ),
                },
            ).returning(device_presence.c.last_heartbeat_at)
        )
        assert isinstance(value, datetime)
        return value

    async def snapshot(self, identifiers: list[UUID]) -> list[PresenceFact]:
        rows = (
            await self._work.session.execute(
                sa.select(
                    devices.c.id.label("device_id"),
                    users.c.status,
                    users.c.auth_epoch,
                    device_presence.c.auth_epoch.label("heartbeat_epoch"),
                    device_presence.c.last_heartbeat_at,
                    sa.func.statement_timestamp(type_=sa.DateTime(timezone=True)).label(
                        "checked_at"
                    ),
                )
                .select_from(
                    devices.join(users, users.c.id == devices.c.id).outerjoin(
                        device_presence, device_presence.c.device_id == devices.c.id
                    )
                )
                .where(devices.c.id.in_(identifiers))
            )
        ).mappings()
        return [PresenceFact(**dict(row)) for row in rows]


class SqlPresenceWork(SqlAlchemyUnitOfWork):
    @property
    def presence(self) -> SqlPresenceRepository:
        return SqlPresenceRepository(self)
