"""Scoped administrative sessions and read-only security audit use cases."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from api_platform.application.identity_self_service import SessionMetadata
from api_platform.application.identity_sessions import (
    AuthenticationFailed,
    RefreshState,
    SessionSecurity,
)
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    IdentityNotFound,
    TokenUser,
)
from api_platform.application.identity_users import InvalidUserRequest, UserRepository, _owner
from api_platform.application.transactions import UnitOfWork


@dataclass(frozen=True)
class AuditMetadata:
    id: UUID
    actor_id: UUID | None
    actor_type: str
    action: str
    target_id: UUID | None
    outcome: str
    occurred_at: datetime
    request_id: str | None


class ManagementRepository(UserRepository, Protocol):
    async def session_page(
        self, target: UUID, page: int, size: int
    ) -> tuple[list[SessionMetadata], int]: ...
    async def audit_page(self, page: int, size: int) -> tuple[list[AuditMetadata], int]: ...
    async def lock_selected_sessions(self, ids: list[UUID]) -> None: ...
    async def refresh(self, credential: UUID) -> RefreshState | None: ...
    async def revoke_session(self, target: UUID, now: datetime) -> None: ...


class ManagementWork(UnitOfWork, Protocol):
    @property
    def management(self) -> ManagementRepository: ...


def _pagination(page: int, size: int) -> None:
    if type(page) is not int or type(size) is not int or page < 1 or not 1 <= size <= 100:
        raise InvalidUserRequest


async def _scope(
    repo: ManagementRepository, actor: ActorReference, target: UUID, action: str
) -> TokenUser:
    owner, _ = await _owner(repo, actor, action)
    if await repo.metadata(target, owner) is None:
        raise IdentityNotFound
    # The shared metadata range is all / non-privileged plus self / self.
    return owner


async def management_sessions(
    factory: Callable[[], ManagementWork], actor: ActorReference, target: UUID, page: int, size: int
) -> tuple[list[SessionMetadata], int]:
    _pagination(page, size)
    async with factory() as work:
        repo = work.management
        await _scope(repo, actor, target, "session.read")
        for user_id in sorted({actor.user_id, target}):
            await repo.user(user_id, lock=True)
        await repo.session(actor.session_id, lock=True)
        await _scope(repo, actor, target, "session.read")
        return await repo.session_page(target, page, size)


async def management_preflight(
    factory: Callable[[], ManagementWork], actor: ActorReference, target: UUID | None
) -> None:
    async with factory() as work:
        if target is not None:
            await _scope(work.management, actor, target, "session.read")
        else:
            owner, _ = await _owner(work.management, actor, "audit.read")
            if owner.role != "super_admin":
                raise IdentityForbidden


async def revoke_managed_session(
    factory: Callable[[], ManagementWork],
    security: SessionSecurity,
    *,
    actor: ActorReference,
    target: UUID,
    session_id: UUID,
    credential: str | None,
    csrf: str,
    origin: str,
    request_id: str | None = None,
) -> None:
    secret = None
    if target == actor.user_id and session_id == actor.session_id:
        security.check_origin(origin)
        if credential is None:
            raise AuthenticationFailed
        secret = security.parse_refresh(credential)
    async with factory() as work:
        repo = work.management
        await _scope(repo, actor, target, "session.revoke")
        located = await repo.session(session_id)
        if located is None or located.state.user_id != target:
            raise IdentityNotFound
        for user_id in sorted({actor.user_id, target}):
            await repo.user(user_id, lock=True)
        # Ownership is rechecked before acquiring any target-session lock.
        await _scope(repo, actor, target, "session.revoke")
        located = await repo.session(session_id)
        if located is None or located.state.user_id != target:
            raise IdentityNotFound
        await repo.lock_selected_sessions(sorted({actor.session_id, session_id}))
        await _scope(repo, actor, target, "session.revoke")
        current = await repo.session(session_id)
        if current is None or current.state.user_id != target:
            raise IdentityNotFound
        now = datetime.now(UTC)
        if secret is not None:
            refresh = await repo.refresh(secret.id)
            if (
                refresh is None
                or refresh.session_id != actor.session_id
                or not security.matches(secret, refresh.digest)
                or refresh.consumed_at is not None
                or refresh.expires_at <= now
            ):
                raise AuthenticationFailed
            security.check_csrf(current.state, csrf)
        if current.state.revoked_at is None:
            await repo.revoke_session(session_id, now)
            await repo.audit(actor.user_id, session_id, "session.revoke", now, request_id)
            await work.commit()


async def security_audit(
    factory: Callable[[], ManagementWork], actor: ActorReference, page: int, size: int
) -> tuple[list[AuditMetadata], int]:
    _pagination(page, size)
    async with factory() as work:
        owner, _ = await _owner(work.management, actor, "audit.read", lock=True)
        if owner.role != "super_admin":
            raise IdentityForbidden
        return await work.management.audit_page(page, size)
