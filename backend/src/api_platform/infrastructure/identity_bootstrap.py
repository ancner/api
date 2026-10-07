"""SQLAlchemy adapter for the low-frequency guard-protected bootstrap transaction."""

from datetime import datetime
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from api_platform.application.identity_bootstrap import (
    BootstrapUnavailable,
    InitialAdministrator,
)
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import (
    identity_guard,
    roles,
    security_audit_events,
    users,
)


class SqlBootstrapRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_and_check_available(self) -> bool:
        result = await self._session.execute(
            sa.select(identity_guard.c.bootstrapped_at)
            .where(identity_guard.c.id == 1)
            .with_for_update()
        )
        guard = result.one_or_none()
        if guard is None:
            raise BootstrapUnavailable
        if guard.bootstrapped_at is not None:
            return False
        return not bool(
            await self._session.scalar(sa.select(sa.exists().where(users.c.id.is_not(None))))
        )

    async def add_administrator(self, administrator: InitialAdministrator) -> None:
        role_id = await self._session.scalar(
            sa.select(roles.c.id).where(
                roles.c.code == "super_admin", roles.c.principal_type == "human"
            )
        )
        if role_id is None:
            raise BootstrapUnavailable
        await self._session.execute(
            users.insert().values(
                id=administrator.id,
                username=administrator.username,
                display_name=administrator.display_name,
                principal_type="human",
                role_id=role_id,
                status="active",
                password_hash=administrator.password_hash,
                must_change_password=False,
                password_expires_at=None,
                auth_epoch=1,
                created_at=administrator.created_at,
                updated_at=administrator.created_at,
            )
        )

    async def add_bootstrap_audit(self, target_id: UUID, occurred_at: datetime) -> None:
        await self._session.execute(
            security_audit_events.insert().values(
                id=uuid4(),
                actor_id=None,
                actor_type="bootstrap",
                action="identity.bootstrap",
                target_id=target_id,
                outcome="success",
                occurred_at=occurred_at,
                request_id=None,
                details={},
            )
        )

    async def mark_initialized(self, initialized_at: datetime) -> None:
        await self._session.execute(
            identity_guard.update()
            .where(identity_guard.c.id == 1)
            .values(
                bootstrapped_at=initialized_at,
            )
        )


class SqlBootstrapWork(SqlAlchemyUnitOfWork):
    @property
    def bootstrap(self) -> SqlBootstrapRepository:
        return SqlBootstrapRepository(self.session)
