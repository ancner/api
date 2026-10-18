"""Explicit telemetry, independent of business authorization and ownership."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from api_platform.application.identity_sessions import (
    AuthenticationFailed,
    AuthenticationLimiterUnavailable,
)
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    IdentityNotFound,
    StoredToken,
    TokenSecret,
    TokenSecurity,
    TokenSession,
    TokenUser,
    _actor,
)
from api_platform.application.identity_users import InvalidUserRequest
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.device_presence import PresenceObservation, observe_presence


@dataclass(frozen=True)
class HeartbeatActor:
    user_id: UUID
    secret: TokenSecret


@dataclass(frozen=True)
class PresenceFact:
    device_id: UUID
    status: str
    auth_epoch: int
    heartbeat_epoch: int | None
    last_heartbeat_at: datetime | None
    checked_at: datetime


@dataclass(frozen=True)
class PresenceSnapshot:
    items: list[tuple[UUID, PresenceObservation]]
    checked_at: datetime


class PresenceRepository(Protocol):
    async def identity(
        self, actor: HeartbeatActor | ActorReference
    ) -> tuple[TokenUser | None, StoredToken | TokenSession | None]: ...
    async def now(self) -> datetime: ...
    async def heartbeat(self, device_id: UUID, epoch: int, now: datetime) -> datetime: ...
    async def snapshot(self, identifiers: list[UUID]) -> list[PresenceFact]: ...


class PresenceWork(UnitOfWork, Protocol):
    @property
    def presence(self) -> PresenceRepository: ...


async def heartbeat(
    factory: Callable[[], PresenceWork], security: TokenSecurity, actor: HeartbeatActor
) -> datetime:
    async with factory() as work:
        user, token = await work.presence.identity(actor)
        now = await work.presence.now()
        if (
            user is None
            or not isinstance(token, StoredToken)
            or token.metadata.user_id != actor.user_id
            or not security.matches(actor.secret, token.digest)
            or user.state.status != "active"
            or token.metadata.revoked_at is not None
            or token.metadata.created_at > now
            or token.metadata.expires_at <= now
        ):
            raise AuthenticationFailed()
        if (
            not user.device_managed
            or user.role != "api_user"
            or user.state.principal_type != "machine"
            or "device.heartbeat"
            not in (token.metadata.scopes & user.permissions & user.machine_permissions)
        ):
            raise IdentityForbidden()
        recent = await work.presence.heartbeat(actor.user_id, user.state.auth_epoch, now)
        await work.commit()
        return recent


async def snapshot(
    factory: Callable[[], PresenceWork],
    actor: ActorReference,
    identifiers: list[UUID],
    offline_after_seconds: int,
) -> PresenceSnapshot:
    if (
        not 1 <= len(identifiers) <= 20
        or len(set(identifiers)) != len(identifiers)
        or any(key.version != 4 for key in identifiers)
    ):
        raise InvalidUserRequest()
    async with factory() as work:
        user, session = await work.presence.identity(actor)
        owner = _actor(
            user,
            session if isinstance(session, TokenSession) else None,
            "device.presence.read",
            await work.presence.now(),
        )
        if (
            owner.role != "super_admin"
            or owner.state.principal_type != "human"
            or "device.read" not in owner.permissions
        ):
            raise IdentityForbidden()
        facts = await work.presence.snapshot(identifiers)
        indexed = {fact.device_id: fact for fact in facts}
        if set(indexed) != set(identifiers):
            raise IdentityNotFound()
        try:
            items = [
                (
                    key,
                    observe_presence(
                        status=indexed[key].status,
                        auth_epoch=indexed[key].auth_epoch,
                        heartbeat_epoch=indexed[key].heartbeat_epoch,
                        last_heartbeat_at=indexed[key].last_heartbeat_at,
                        checked_at=indexed[key].checked_at,
                        offline_after_seconds=offline_after_seconds,
                    ),
                )
                for key in identifiers
            ]
        except ValueError:
            raise AuthenticationLimiterUnavailable() from None
        return PresenceSnapshot(items, indexed[identifiers[0]].checked_at)
