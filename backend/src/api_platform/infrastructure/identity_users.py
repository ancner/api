"""User persistence with visibility filters shared by rows and counts."""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from api_platform.application.identity_tokens import TokenSession, TokenUser
from api_platform.application.identity_users import FixedRole, IdentityConflict, UserMetadata
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import (
    api_tokens,
    auth_sessions,
    devices,
    roles,
    users,
)
from api_platform.infrastructure.identity_self_service import SqlSelfRepository
from api_platform.infrastructure.identity_tokens import SqlTokenRepository


class SqlUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._actors = SqlTokenRepository(session)

    async def user(self, user_id: UUID, *, lock: bool = False) -> TokenUser | None:
        return await self._actors.user(user_id, lock=lock)

    async def session(self, session_id: UUID, *, lock: bool = False) -> TokenSession | None:
        return await self._actors.session(session_id, lock=lock)

    async def roles(self) -> list[FixedRole]:
        rows = (
            (await self._session.execute(sa.select(roles).order_by(roles.c.code))).mappings().all()
        )
        return [FixedRole(**dict(row)) for row in rows]

    async def role(self, code: str) -> FixedRole | None:
        row = (
            (await self._session.execute(sa.select(roles).where(roles.c.code == code)))
            .mappings()
            .one_or_none()
        )
        return None if row is None else FixedRole(**dict(row))

    @staticmethod
    def _visibility(viewer: TokenUser) -> sa.ColumnElement[bool]:
        if viewer.role == "super_admin":
            return sa.true()
        if viewer.role == "admin":
            return sa.or_(users.c.id == viewer.state.id, roles.c.code.in_(["user", "api_user"]))
        return users.c.id == viewer.state.id

    def _query(self, viewer: TokenUser) -> sa.Select[tuple[Any, ...]]:
        names = (
            "id",
            "username",
            "display_name",
            "principal_type",
            "status",
            "must_change_password",
            "created_at",
            "updated_at",
        )
        return (
            sa.select(
                *(users.c[name] for name in names),
                roles.c.code.label("role_code"),
                sa.exists()
                .where(devices.c.id == users.c.id)
                .correlate(users)
                .label("device_managed"),
            )
            .join(roles, roles.c.id == users.c.role_id)
            .where(self._visibility(viewer))
        )

    async def metadata(self, user_id: UUID, viewer: TokenUser) -> UserMetadata | None:
        row = (
            (await self._session.execute(self._query(viewer).where(users.c.id == user_id)))
            .mappings()
            .one_or_none()
        )
        return None if row is None else UserMetadata(**dict(row))

    async def page(self, viewer: TokenUser, page: int, size: int) -> tuple[list[UserMetadata], int]:
        query = (
            self._query(viewer)
            .order_by(users.c.created_at, users.c.id)
            .offset((page - 1) * size)
            .limit(size)
        )
        rows = (await self._session.execute(query)).mappings().all()
        total = await self._session.scalar(
            sa.select(sa.func.count())
            .select_from(users.join(roles, roles.c.id == users.c.role_id))
            .where(self._visibility(viewer))
        )
        return [UserMetadata(**dict(row)) for row in rows], int(total or 0)

    async def guard(self) -> None:
        await SqlSelfRepository(self._session).guard()

    async def lock_sessions(self, user_ids: list[UUID]) -> None:
        await self._session.execute(
            sa.select(auth_sessions.c.id)
            .where(auth_sessions.c.user_id.in_(user_ids))
            .order_by(auth_sessions.c.id)
            .with_for_update()
        )

    async def available_admins(self) -> int:
        total = await self._session.scalar(
            sa.select(sa.func.count())
            .select_from(users.join(roles, users.c.role_id == roles.c.id))
            .where(
                roles.c.code == "super_admin",
                users.c.principal_type == "human",
                users.c.status == "active",
                users.c.must_change_password.is_(False),
                users.c.password_hash.is_not(None),
                users.c.password_expires_at.is_(None),
            )
        )
        return int(total or 0)

    async def change(
        self,
        target: UUID,
        action: str,
        value: str | FixedRole | None,
        encoded: str | None,
        expires: datetime | None,
        now: datetime,
        invalidate: bool,
        revoke_tokens: bool,
    ) -> None:
        fields: dict[str, Any] = {"updated_at": now}
        if action == "user.status.update":
            fields["status"] = value
        if isinstance(value, FixedRole):
            current = await self.user(target)
            assert current is not None
            fields.update(role_id=value.id, principal_type=value.principal_type)
            if current.state.principal_type != value.principal_type:
                fields.update(
                    password_hash=encoded,
                    must_change_password=encoded is not None,
                    password_expires_at=expires,
                )
        if action == "user.password.reset":
            fields.update(
                password_hash=encoded, must_change_password=True, password_expires_at=expires
            )
        if invalidate:
            fields["auth_epoch"] = users.c.auth_epoch + 1
            await self._session.execute(
                auth_sessions.update()
                .where(auth_sessions.c.user_id == target, auth_sessions.c.revoked_at.is_(None))
                .values(revoked_at=now, revocation_reason=action)
            )
        if revoke_tokens:
            await self._session.execute(
                sa.select(api_tokens.c.id)
                .where(api_tokens.c.user_id == target)
                .order_by(api_tokens.c.id)
                .with_for_update()
            )
            await self._session.execute(
                api_tokens.update()
                .where(api_tokens.c.user_id == target, api_tokens.c.revoked_at.is_(None))
                .values(revoked_at=now)
            )
        await self._session.execute(users.update().where(users.c.id == target).values(**fields))

    async def create(
        self, user: UserMetadata, role: FixedRole, encoded: str | None, expires: datetime | None
    ) -> None:
        query = (
            insert(users)
            .values(
                id=user.id,
                username=user.username,
                display_name=user.display_name,
                principal_type=user.principal_type,
                role_id=role.id,
                status=user.status,
                password_hash=encoded,
                must_change_password=user.must_change_password,
                password_expires_at=expires,
                auth_epoch=1,
                created_at=user.created_at,
                updated_at=user.updated_at,
            )
            .on_conflict_do_nothing(index_elements=[users.c.username])
            .returning(users.c.id)
        )
        if await self._session.scalar(query) is None:
            raise IdentityConflict

    async def audit(
        self, actor: UUID, target: UUID, action: str, now: datetime, request_id: str | None
    ) -> None:
        await self._actors.audit(actor, target, action, now, request_id)


class SqlUserWork(SqlAlchemyUnitOfWork):
    @property
    def users(self) -> SqlUserRepository:
        return SqlUserRepository(self.session)
