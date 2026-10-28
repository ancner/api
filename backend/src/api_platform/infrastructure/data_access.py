"""Persistence for model access keys and the per-model public principal; no commits."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api_platform.application.data_routes import DataRoute
from api_platform.application.data_states import AccessContext, TypeSettings
from api_platform.application.data_types import DataActor
from api_platform.application.identity_tokens import (
    StoredToken,
    TokenMetadata,
    TokenSession,
    TokenUser,
)
from api_platform.infrastructure.claim_schema import data_claim_requests
from api_platform.infrastructure.data_routes import route_from
from api_platform.infrastructure.data_schema import data_records, data_routes, data_types
from api_platform.infrastructure.data_states import SqlStateRepository
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import (
    api_token_permissions,
    api_tokens,
    permissions,
    roles,
    users,
)
from api_platform.infrastructure.identity_tokens import SqlTokenRepository
from api_platform.infrastructure.status_schema import (
    data_access_keys,
    data_record_states,
    data_type_settings,
)


async def create_guest_user(
    session: AsyncSession, user_id: UUID, username: str, display_name: str, now: datetime
) -> None:
    """A passwordless machine principal (role api_user) that can only act through a model key."""
    role_id = await session.scalar(
        sa.select(roles.c.id).where(roles.c.code == "api_user", roles.c.principal_type == "machine")
    )
    if role_id is None:
        raise LookupError("api_user role is missing")
    await session.execute(
        users.insert().values(
            id=user_id,
            username=username,
            display_name=display_name,
            principal_type="machine",
            role_id=role_id,
            status="active",
            password_hash=None,
            must_change_password=False,
            password_expires_at=None,
            auth_epoch=1,
            created_at=now,
            updated_at=now,
        )
    )


class SqlAccessRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work
        self._tokens = SqlTokenRepository(work.session)
        self._states = SqlStateRepository(work)

    async def identity(
        self, actor: DataActor
    ) -> tuple[TokenUser | None, TokenSession | StoredToken | None]:
        return await self._states.identity(actor)

    async def type_exists(self, type_id: UUID) -> bool:
        return await self._states.type_exists(type_id)

    async def create_key(
        self, type_id: UUID, user_id: UUID, username: str, display_name: str, token: StoredToken
    ) -> None:
        now = token.metadata.created_at
        await create_guest_user(self._work.session, user_id, username, display_name, now)
        await self._tokens.create(token)
        await self._work.session.execute(
            data_access_keys.insert().values(
                token_id=token.metadata.id, type_id=type_id, user_id=user_id, created_at=now
            )
        )

    async def keys(self, type_id: UUID) -> list[TokenMetadata]:
        session = self._work.session
        rows = (
            (
                await session.execute(
                    sa.select(
                        api_tokens.c.id,
                        api_tokens.c.user_id,
                        api_tokens.c.name,
                        api_tokens.c.created_at,
                        api_tokens.c.expires_at,
                        api_tokens.c.created_by,
                        api_tokens.c.revoked_at,
                        api_tokens.c.secret_ciphertext.is_not(None).label("revealable"),
                    )
                    .join(data_access_keys, data_access_keys.c.token_id == api_tokens.c.id)
                    .where(data_access_keys.c.type_id == type_id)
                    .order_by(api_tokens.c.created_at.desc(), api_tokens.c.id)
                )
            )
            .mappings()
            .all()
        )
        granted: dict[UUID, set[str]] = {}
        if rows:
            links = await session.execute(
                sa.select(api_token_permissions.c.token_id, permissions.c.code)
                .join(permissions, permissions.c.id == api_token_permissions.c.permission_id)
                .where(api_token_permissions.c.token_id.in_([row["id"] for row in rows]))
            )
            for token_id, code in links:
                granted.setdefault(token_id, set()).add(code)
        return [
            TokenMetadata(**dict(row), scopes=frozenset(granted.get(row["id"], set())))
            for row in rows
        ]

    async def key(self, type_id: UUID, token_id: UUID) -> StoredToken | None:
        bound = await self._work.session.scalar(
            sa.select(
                sa.exists().where(
                    data_access_keys.c.token_id == token_id, data_access_keys.c.type_id == type_id
                )
            )
        )
        return await self._tokens.token(token_id) if bound else None

    async def revoke(self, token_id: UUID, now: datetime) -> None:
        await self._tokens.revoke(token_id, now)

    async def unbind(self, token_id: UUID) -> None:
        await self._work.session.execute(
            data_access_keys.delete().where(data_access_keys.c.token_id == token_id)
        )

    async def audit(
        self, actor: DataActor, action: str, target: UUID, details: dict[str, str], request_id: str
    ) -> None:
        await self._states.audit(actor, action, target, details, request_id)


class SqlAccessWork(SqlAlchemyUnitOfWork):
    @property
    def keys(self) -> SqlAccessRepository:
        return SqlAccessRepository(self)


@asynccontextmanager
async def access_work(sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[SqlAccessWork]:
    async with SqlAccessWork(sessions) as work:
        yield work


class SqlPublicRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work
        self._states = SqlStateRepository(work)

    async def type_by_code(self, code: str) -> UUID | None:
        return await self._states.type_by_code(code)

    async def settings(self, type_id: UUID, *, lock: bool = False) -> TypeSettings:
        return await self._states.settings(type_id, lock=lock)

    async def access(self, actor: DataActor, type_id: UUID) -> AccessContext:
        return await self._states.access(actor, type_id)

    async def route(self, code: str) -> DataRoute | None:
        row = (
            (
                await self._work.session.execute(
                    sa.select(data_routes).where(data_routes.c.code == code)
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else route_from(row)

    async def model_in_route(self, route_id: UUID, model: str) -> UUID | None:
        return await self._work.session.scalar(
            sa.select(data_types.c.id).where(
                data_types.c.code == model, data_types.c.route_id == route_id
            )
        )

    async def record_id(self, type_id: UUID, seq: int) -> UUID | None:
        return await self._work.session.scalar(
            sa.select(data_records.c.id).where(
                data_records.c.type_id == type_id, data_records.c.seq == seq
            )
        )

    async def model_info(self, type_id: UUID) -> dict[str, object]:
        row = (
            (
                await self._work.session.execute(
                    sa.select(data_types.c.code, data_types.c.name, data_types.c.status).where(
                        data_types.c.id == type_id
                    )
                )
            )
            .mappings()
            .one()
        )
        definition = await self._work.session.scalar(
            sa.select(data_types.c.definition).where(data_types.c.id == type_id)
        )
        fields = [
            {
                "name": str(item["pointer"]).lstrip("/"),
                "types": item.get("kinds", []),
                "required": bool(item.get("required", False)),
            }
            for item in (definition or {}).get("fields", [])
        ]
        listed = [str(p["code"]) for p in (definition or {}).get("projections", [])]
        return {
            **dict(row),
            "fields": fields,
            "list_fields": listed,
            "dedup": (definition or {}).get("mode", "content"),
        }

    async def route_models(self, route_id: UUID) -> list[dict[str, object]]:
        rows = (
            (
                await self._work.session.execute(
                    sa.select(data_types.c.code, data_types.c.name, data_types.c.status)
                    .where(data_types.c.route_id == route_id)
                    .order_by(data_types.c.created_at, data_types.c.id)
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]

    async def release_expired(self, type_id: UUID, cutoff: datetime, now: datetime) -> int:
        result = await self._work.session.execute(
            data_record_states.update()
            .where(
                data_record_states.c.type_id == type_id,
                data_record_states.c.status == "used",
                data_record_states.c.last_claimed_at < cutoff,
            )
            .values(status="unused", updated_at=now)
        )
        return int(result.rowcount or 0)  # type: ignore[attr-defined]

    async def state_counts(self, type_id: UUID) -> dict[str, int]:
        rows = await self._work.session.execute(
            sa.select(data_record_states.c.status, sa.func.count())
            .where(data_record_states.c.type_id == type_id)
            .group_by(data_record_states.c.status)
        )
        return {str(status): int(count) for status, count in rows.all()}

    async def record_seq(self, record_id: UUID) -> int | None:
        value = await self._work.session.scalar(
            sa.select(data_records.c.seq).where(data_records.c.id == record_id)
        )
        return None if value is None else int(value)

    async def claim_for(self, type_id: UUID, seq: int, subject: UUID) -> UUID | None:
        """The caller's latest allocated claim of one numbered record in one model."""
        return await self._work.session.scalar(
            sa.select(data_claim_requests.c.id)
            .join(data_records, data_records.c.id == data_claim_requests.c.record_id)
            .where(
                data_claim_requests.c.requested_type_id == type_id,
                data_claim_requests.c.subject_id == subject,
                data_claim_requests.c.outcome == "allocated",
                data_records.c.seq == seq,
            )
            .order_by(data_claim_requests.c.created_at.desc(), data_claim_requests.c.id)
            .limit(1)
        )

    async def ensure_public_user(self, type_id: UUID, code: str) -> UUID:
        """The model's single shared anonymous principal, created on first use."""
        now = datetime.now(UTC)
        # Make sure the settings row exists, then lock it: concurrent first calls serialize.
        await self._work.session.execute(
            insert(data_type_settings)
            .values(type_id=type_id, updated_at=now)
            .on_conflict_do_nothing(index_elements=[data_type_settings.c.type_id])
        )
        settings = await self._states.settings(type_id, lock=True)
        if settings.public_user_id is not None:
            return settings.public_user_id
        user_id = uuid4()
        await create_guest_user(
            self._work.session,
            user_id,
            f"public-{user_id.hex[:12]}",
            f"游客（公开）：{code}"[:100],
            now,
        )
        await self._work.session.execute(
            data_type_settings.update()
            .where(data_type_settings.c.type_id == type_id)
            .values(public_user_id=user_id, updated_at=now)
        )
        return user_id


class SqlPublicWork(SqlAlchemyUnitOfWork):
    @property
    def public(self) -> SqlPublicRepository:
        return SqlPublicRepository(self)


@asynccontextmanager
async def public_work(sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[SqlPublicWork]:
    async with SqlPublicWork(sessions) as work:
        yield work
