"""Login persistence shares the session repository and explicit transaction owner."""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa

from api_platform.application.identity_login import LoginUser
from api_platform.application.identity_sessions import RefreshSecret, SessionState
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import auth_sessions, refresh_credentials, users
from api_platform.infrastructure.identity_sessions import SqlSessionRepository


class SqlLoginRepository(SqlSessionRepository):
    async def login_user(self, user_id: UUID, *, lock: bool = False) -> LoginUser | None:
        row = await self._row(users, user_id, lock=lock)
        state = self._user(row)
        return (
            None
            if row is None or state is None
            else LoginUser(state, row["username"], row["password_hash"])
        )

    async def reauthenticate(self, session_id: UUID, now: datetime) -> None:
        await self._session.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == session_id)
            .values(reauthenticated_at=now)
        )

    async def _login(self, username: str, *, lock: bool = False) -> LoginUser | None:
        query = sa.select(users).where(users.c.username == username)
        if lock:
            query = query.with_for_update()
        row = (await self._session.execute(query)).mappings().one_or_none()
        state = self._user(row)
        if row is None or state is None:
            return None
        return LoginUser(state, row["username"], row["password_hash"])

    async def find_login(self, username: str) -> LoginUser | None:
        return await self._login(username)

    async def lock_login(self, username: str) -> LoginUser | None:
        return await self._login(username, lock=True)

    async def create_session(
        self,
        session: SessionState,
        refresh: RefreshSecret,
        now: datetime,
    ) -> None:
        await self._session.execute(
            auth_sessions.insert().values(
                id=session.id,
                user_id=session.user_id,
                auth_epoch=session.auth_epoch,
                csrf_nonce=session.csrf_nonce,
                created_at=now,
                last_refreshed_at=now,
                idle_expires_at=session.idle_expires_at,
                absolute_expires_at=session.absolute_expires_at,
            )
        )
        await self._session.execute(
            refresh_credentials.insert().values(
                id=refresh.id,
                session_id=session.id,
                secret_digest=refresh.digest,
                created_at=now,
                expires_at=session.idle_expires_at,
            )
        )

    async def rehash(self, user: LoginUser, encoded: str, now: datetime) -> None:
        await self._session.execute(
            users.update()
            .where(users.c.id == user.state.id)
            .values(
                password_hash=encoded,
                updated_at=now,
            )
        )


class SqlLoginWork(SqlAlchemyUnitOfWork):
    @property
    def sessions(self) -> SqlLoginRepository:
        return SqlLoginRepository(self.session)
