"""Persistence for own password and sessions; no commits or credential metadata leaks."""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa

from api_platform.application.identity_self_service import SessionMetadata
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_login import SqlLoginRepository
from api_platform.infrastructure.identity_schema import (
    auth_sessions,
    identity_guard,
    permissions,
    role_permissions,
    users,
)


class SqlSelfRepository(SqlLoginRepository):
    async def guard(self) -> None:
        row = await self._session.scalar(
            sa.select(identity_guard.c.id).where(identity_guard.c.id == 1).with_for_update()
        )
        if row is None:
            raise RuntimeError("Identity guard unavailable")

    async def allowed(self, user_id: UUID, action: str) -> bool:
        query = (
            sa.select(permissions.c.id)
            .join(role_permissions, permissions.c.id == role_permissions.c.permission_id)
            .join(users, users.c.role_id == role_permissions.c.role_id)
            .where(users.c.id == user_id, permissions.c.code == action)
        )
        return await self._session.scalar(query) is not None

    async def password(self, user_id: UUID, encoded: str, now: datetime) -> None:
        await self._session.execute(
            users.update()
            .where(users.c.id == user_id)
            .values(
                password_hash=encoded,
                auth_epoch=users.c.auth_epoch + 1,
                must_change_password=False,
                password_expires_at=None,
                updated_at=now,
            )
        )

    async def lock_all_sessions(self, user_id: UUID) -> None:
        await self._session.execute(
            sa.select(auth_sessions.c.id)
            .where(auth_sessions.c.user_id == user_id)
            .order_by(auth_sessions.c.id)
            .with_for_update()
        )

    async def revoke_all(self, user_id: UUID, now: datetime) -> None:
        await self._session.execute(
            auth_sessions.update()
            .where(auth_sessions.c.user_id == user_id, auth_sessions.c.revoked_at.is_(None))
            .values(revoked_at=now, revocation_reason="password_change")
        )

    async def page(self, user_id: UUID, page: int, size: int) -> tuple[list[SessionMetadata], int]:
        names = (
            "id",
            "created_at",
            "last_refreshed_at",
            "idle_expires_at",
            "absolute_expires_at",
            "revoked_at",
        )
        query = (
            sa.select(*(auth_sessions.c[name] for name in names))
            .where(auth_sessions.c.user_id == user_id)
            .order_by(auth_sessions.c.created_at, auth_sessions.c.id)
            .offset((page - 1) * size)
            .limit(size)
        )
        rows = (await self._session.execute(query)).mappings().all()
        total = await self._session.scalar(
            sa.select(sa.func.count())
            .select_from(auth_sessions)
            .where(auth_sessions.c.user_id == user_id)
        )
        return [SessionMetadata(**dict(row)) for row in rows], int(total or 0)


class SqlSelfWork(SqlAlchemyUnitOfWork):
    @property
    def sessions(self) -> SqlSelfRepository:
        return SqlSelfRepository(self.session)
