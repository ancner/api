"""SQL persistence adapter; locks are acquired only in application-defined order."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from api_platform.application.identity_sessions import (
    RefreshSecret,
    RefreshState,
    SessionState,
    SessionUser,
)
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import (
    auth_sessions,
    refresh_credentials,
    security_audit_events,
    users,
)


class SqlSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _row(
        self,
        table: sa.Table,
        identifier: UUID,
        *,
        lock: bool = False,
    ) -> sa.RowMapping | None:
        query = sa.select(table).where(table.c.id == identifier)
        if lock:
            query = query.with_for_update()
        return (await self._session.execute(query)).mappings().one_or_none()

    @staticmethod
    def _user(row: sa.RowMapping | None) -> SessionUser | None:
        if row is None:
            return None
        return SessionUser(
            **{
                name: row[name]
                for name in (
                    "id",
                    "principal_type",
                    "status",
                    "auth_epoch",
                    "must_change_password",
                    "password_expires_at",
                )
            }
        )

    @staticmethod
    def _state(row: sa.RowMapping | None) -> SessionState | None:
        if row is None:
            return None
        return SessionState(
            **{
                name: row[name]
                for name in (
                    "id",
                    "user_id",
                    "auth_epoch",
                    "csrf_nonce",
                    "idle_expires_at",
                    "absolute_expires_at",
                    "revoked_at",
                )
            }
        )

    @staticmethod
    def _refresh(row: sa.RowMapping | None) -> RefreshState | None:
        if row is None:
            return None
        return RefreshState(
            row["id"],
            row["session_id"],
            row["secret_digest"],
            row["expires_at"],
            row["consumed_at"],
        )

    async def find_user(self, user_id: UUID) -> SessionUser | None:
        return self._user(await self._row(users, user_id))

    async def lock_user(self, user_id: UUID) -> SessionUser | None:
        return self._user(await self._row(users, user_id, lock=True))

    async def find_session(self, session_id: UUID) -> SessionState | None:
        return self._state(await self._row(auth_sessions, session_id))

    async def lock_session(self, session_id: UUID) -> SessionState | None:
        return self._state(await self._row(auth_sessions, session_id, lock=True))

    async def find_refresh(self, credential_id: UUID) -> RefreshState | None:
        return self._refresh(await self._row(refresh_credentials, credential_id))

    async def lock_refresh(self, credential_id: UUID) -> RefreshState | None:
        return self._refresh(await self._row(refresh_credentials, credential_id, lock=True))

    async def rotate(
        self,
        old: RefreshState,
        new: RefreshSecret,
        session: SessionState,
        now: datetime,
        expires_at: datetime,
    ) -> None:
        await self._session.execute(
            refresh_credentials.update()
            .where(refresh_credentials.c.id == old.id)
            .values(consumed_at=now)
        )
        await self._session.execute(
            refresh_credentials.insert().values(
                id=new.id,
                session_id=session.id,
                secret_digest=new.digest,
                created_at=now,
                expires_at=expires_at,
                consumed_at=None,
            )
        )
        await self._session.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == session.id)
            .values(last_refreshed_at=now, idle_expires_at=expires_at)
        )

    async def revoke(self, session_id: UUID, now: datetime, reason: str) -> None:
        await self._session.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == session_id)
            .values(revoked_at=now, revocation_reason=reason)
        )

    async def audit(
        self,
        user_id: UUID,
        session_id: UUID,
        action: str,
        now: datetime,
    ) -> None:
        values: dict[str, Any] = dict(
            id=uuid4(),
            actor_id=user_id,
            actor_type="human",
            action=action,
            target_id=session_id,
            outcome="success",
            occurred_at=now,
            request_id=None,
            details={},
        )
        await self._session.execute(security_audit_events.insert().values(**values))


class SqlSessionWork(SqlAlchemyUnitOfWork):
    @property
    def sessions(self) -> SqlSessionRepository:
        return SqlSessionRepository(self.session)
