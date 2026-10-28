"""Core adapter for token transactions; never commits or exposes digests as metadata."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from api_platform.application.identity_tokens import (
    SealedToken,
    StoredToken,
    TokenMetadata,
    TokenSession,
    TokenUser,
)
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import (
    api_token_permissions,
    api_tokens,
    auth_sessions,
    devices,
    permissions,
    role_permissions,
    roles,
    security_audit_events,
    users,
)
from api_platform.infrastructure.identity_sessions import SqlSessionRepository


class SqlTokenRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._rows = SqlSessionRepository(session)

    async def page(
        self, user_id: UUID, page: int, page_size: int
    ) -> tuple[list[TokenMetadata], int]:
        # Select only public metadata; never fetch credential digests for list responses.
        columns: list[sa.ColumnElement[Any]] = [
            api_tokens.c[name]
            for name in (
                "id",
                "user_id",
                "name",
                "created_at",
                "expires_at",
                "created_by",
                "revoked_at",
            )
        ]
        columns.append(api_tokens.c.secret_ciphertext.is_not(None).label("revealable"))
        query = (
            sa.select(*columns)
            .where(api_tokens.c.user_id == user_id)
            .order_by(api_tokens.c.created_at, api_tokens.c.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        rows = (await self._session.execute(query)).mappings().all()
        granted: dict[UUID, set[str]] = {}
        if rows:
            links = await self._session.execute(
                sa.select(api_token_permissions.c.token_id, permissions.c.code)
                .join(permissions, permissions.c.id == api_token_permissions.c.permission_id)
                .where(api_token_permissions.c.token_id.in_([row["id"] for row in rows]))
            )
            for token_id, code in links:
                granted.setdefault(token_id, set()).add(code)
        total = await self._session.scalar(
            sa.select(sa.func.count())
            .select_from(api_tokens)
            .where(api_tokens.c.user_id == user_id)
        )
        return [
            TokenMetadata(**dict(row), scopes=frozenset(granted.get(row["id"], set())))
            for row in rows
        ], int(total or 0)

    async def user(self, user_id: UUID, *, lock: bool = False) -> TokenUser | None:
        row = await self._rows._row(users, user_id, lock=lock)
        state = self._rows._user(row)
        if state is None or row is None:
            return None
        role = await self._session.scalar(
            sa.select(roles.c.code).where(roles.c.id == row["role_id"])
        )
        query = (
            sa.select(permissions.c.code, permissions.c.machine_allowed)
            .join(role_permissions, permissions.c.id == role_permissions.c.permission_id)
            .where(role_permissions.c.role_id == row["role_id"])
        )
        granted = (await self._session.execute(query)).all()
        return TokenUser(
            state,
            str(role),
            frozenset(r.code for r in granted),
            frozenset(r.code for r in granted if r.machine_allowed),
            bool(await self._session.scalar(sa.select(sa.exists().where(devices.c.id == user_id)))),
        )

    async def session(self, session_id: UUID, *, lock: bool = False) -> TokenSession | None:
        row = await self._rows._row(auth_sessions, session_id, lock=lock)
        state = self._rows._state(row)
        return (
            None if state is None or row is None else TokenSession(state, row["reauthenticated_at"])
        )

    async def token(self, token_id: UUID, *, lock: bool = False) -> StoredToken | None:
        row = await self._rows._row(api_tokens, token_id, lock=lock)
        if row is None:
            return None
        query = (
            sa.select(permissions.c.code)
            .join(api_token_permissions, permissions.c.id == api_token_permissions.c.permission_id)
            .where(api_token_permissions.c.token_id == token_id)
        )
        scopes = frozenset(await self._session.scalars(query))
        meta = TokenMetadata(
            id=row["id"],
            user_id=row["user_id"],
            name=row["name"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            created_by=row["created_by"],
            revoked_at=row["revoked_at"],
            scopes=scopes,
        )
        sealed = (
            None
            if row["secret_ciphertext"] is None
            else SealedToken(
                row["secret_key_id"], bytes(row["secret_nonce"]), bytes(row["secret_ciphertext"])
            )
        )
        return StoredToken(meta, row["secret_digest"], sealed)

    async def create(self, token: StoredToken) -> None:
        meta = token.metadata
        await self._session.execute(
            api_tokens.insert().values(
                id=meta.id,
                user_id=meta.user_id,
                name=meta.name,
                secret_digest=token.digest,
                created_at=meta.created_at,
                expires_at=meta.expires_at,
                created_by=meta.created_by,
                revoked_at=meta.revoked_at,
                secret_key_id=token.sealed.key_id if token.sealed else None,
                secret_nonce=token.sealed.nonce if token.sealed else None,
                secret_ciphertext=token.sealed.ciphertext if token.sealed else None,
            )
        )
        for scope in sorted(meta.scopes):
            permission_id = await self._session.scalar(
                sa.select(permissions.c.id).where(permissions.c.code == scope)
            )
            await self._session.execute(
                api_token_permissions.insert().values(token_id=meta.id, permission_id=permission_id)
            )

    async def revoke(self, token_id: UUID, now: datetime) -> None:
        await self._session.execute(
            api_tokens.update().where(api_tokens.c.id == token_id).values(revoked_at=now)
        )

    async def audit(
        self, actor: UUID, target: UUID, action: str, now: datetime, request_id: str | None
    ) -> None:
        await self._session.execute(
            security_audit_events.insert().values(
                id=uuid4(),
                actor_id=actor,
                actor_type="human",
                action=action,
                target_id=target,
                outcome="success",
                occurred_at=now,
                request_id=request_id,
                details={},
            )
        )


class SqlTokenWork(SqlAlchemyUnitOfWork):
    @property
    def tokens(self) -> SqlTokenRepository:
        return SqlTokenRepository(self.session)
