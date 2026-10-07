"""Management persistence selects only public session and audit fields."""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa

from api_platform.application.identity_management import AuditMetadata
from api_platform.application.identity_self_service import SessionMetadata
from api_platform.application.identity_sessions import RefreshState
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import auth_sessions, security_audit_events
from api_platform.infrastructure.identity_self_service import SqlSelfRepository
from api_platform.infrastructure.identity_sessions import SqlSessionRepository
from api_platform.infrastructure.identity_users import SqlUserRepository


class SqlManagementRepository(SqlUserRepository):
    async def session_page(
        self, target: UUID, page: int, size: int
    ) -> tuple[list[SessionMetadata], int]:
        return await SqlSelfRepository(self._session).page(target, page, size)

    async def audit_page(self, page: int, size: int) -> tuple[list[AuditMetadata], int]:
        names = (
            "id",
            "actor_id",
            "actor_type",
            "action",
            "target_id",
            "outcome",
            "occurred_at",
            "request_id",
        )
        query = (
            sa.select(*(security_audit_events.c[name] for name in names))
            .order_by(security_audit_events.c.occurred_at, security_audit_events.c.id)
            .offset((page - 1) * size)
            .limit(size)
        )
        rows = (await self._session.execute(query)).mappings().all()
        total = await self._session.scalar(
            sa.select(sa.func.count()).select_from(security_audit_events)
        )
        return [AuditMetadata(**dict(row)) for row in rows], int(total or 0)

    async def lock_selected_sessions(self, ids: list[UUID]) -> None:
        await self._session.execute(
            sa.select(auth_sessions.c.id)
            .where(auth_sessions.c.id.in_(ids))
            .order_by(auth_sessions.c.id)
            .with_for_update()
        )

    async def refresh(self, credential: UUID) -> RefreshState | None:
        return await SqlSessionRepository(self._session).lock_refresh(credential)

    async def revoke_session(self, target: UUID, now: datetime) -> None:
        await SqlSessionRepository(self._session).revoke(target, now, "management_revoke")


class SqlManagementWork(SqlAlchemyUnitOfWork):
    @property
    def management(self) -> SqlManagementRepository:
        return SqlManagementRepository(self.session)
