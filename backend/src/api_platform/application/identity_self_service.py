"""Own password and session management, with explicit transaction boundaries."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from api_platform.application.identity_login import (
    LoginLimiter,
    LoginPasswords,
    LoginRepository,
    LoginWork,
)
from api_platform.application.identity_reauthentication import _check
from api_platform.application.identity_sessions import (
    AuthenticationFailed,
    SessionSecurity,
    _valid_session,
)
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    IdentityNotFound,
    IdentityPasswordChangeRequired,
)


@dataclass(frozen=True)
class SessionMetadata:
    id: UUID
    created_at: datetime
    last_refreshed_at: datetime
    idle_expires_at: datetime
    absolute_expires_at: datetime
    revoked_at: datetime | None


class SelfRepository(LoginRepository, Protocol):
    async def guard(self) -> None: ...
    async def allowed(self, user_id: UUID, action: str) -> bool: ...
    async def password(self, user_id: UUID, encoded: str, now: datetime) -> None: ...
    async def lock_all_sessions(self, user_id: UUID) -> None: ...
    async def revoke_all(self, user_id: UUID, now: datetime) -> None: ...
    async def page(
        self, user_id: UUID, page: int, size: int
    ) -> tuple[list[SessionMetadata], int]: ...


class SelfWork(LoginWork, Protocol):
    @property
    def sessions(self) -> SelfRepository: ...


class Passwords(LoginPasswords, Protocol):
    async def hash(self, password: str, username: str) -> str: ...


async def password_preflight(
    factory: Callable[[], SelfWork],
    security: SessionSecurity,
    limiter: LoginLimiter,
    *,
    actor: ActorReference,
    credential: str,
    csrf: str,
    origin: str,
    peer: str,
) -> None:
    security.check_origin(origin)
    await limiter.check_ip(peer)
    secret = security.parse_refresh(credential)
    async with factory() as work:
        await _check(work, security, actor, secret, csrf, allow_temporary=True)
        if not await work.sessions.allowed(actor.user_id, "profile.password.change"):
            raise IdentityForbidden


async def change_password(
    factory: Callable[[], SelfWork],
    security: SessionSecurity,
    passwords: Passwords,
    limiter: LoginLimiter,
    *,
    actor: ActorReference,
    credential: str,
    csrf: str,
    origin: str,
    peer: str,
    current_password: str,
    new_password: str,
    ip_limit_checked: bool = False,
) -> None:
    security.check_origin(origin)
    if not ip_limit_checked:
        await limiter.check_ip(peer)
    secret = security.parse_refresh(credential)
    async with factory() as work:
        snapshot = await _check(work, security, actor, secret, csrf, allow_temporary=True)
        if not await work.sessions.allowed(actor.user_id, "profile.password.change"):
            raise IdentityForbidden
    await limiter.check_username(snapshot.username)
    if snapshot.password_hash is None or not await passwords.verify(
        current_password, snapshot.password_hash
    ):
        await limiter.failed(snapshot.username)
        raise AuthenticationFailed
    encoded = await passwords.hash(new_password, snapshot.username)
    async with factory() as work:
        await work.sessions.guard()
        await work.sessions.lock_user(actor.user_id)
        await work.sessions.lock_all_sessions(actor.user_id)
        current = await _check(work, security, actor, secret, csrf, lock=True, allow_temporary=True)
        if (
            current.password_hash != snapshot.password_hash
            or current.state.auth_epoch != snapshot.state.auth_epoch
        ):
            raise AuthenticationFailed
        if not await work.sessions.allowed(actor.user_id, "profile.password.change"):
            raise IdentityForbidden
        now = datetime.now(UTC)
        await work.sessions.password(actor.user_id, encoded, now)
        await work.sessions.revoke_all(actor.user_id, now)
        await work.sessions.audit(actor.user_id, actor.session_id, "profile.password.change", now)
        await work.commit()


async def _actor(
    repo: SelfRepository, actor: ActorReference, action: str, *, temporary: bool = False
) -> None:
    user = await repo.lock_user(actor.user_id)
    session = await repo.lock_session(actor.session_id)
    if user is None or session is None or not _valid_session(user, session, datetime.now(UTC)):
        raise AuthenticationFailed
    if user.must_change_password and not temporary:
        raise IdentityPasswordChangeRequired
    if not await repo.allowed(actor.user_id, action):
        raise IdentityForbidden


async def own_sessions(
    factory: Callable[[], SelfWork], *, actor: ActorReference, page: int = 1, size: int = 20
) -> tuple[list[SessionMetadata], int]:
    if type(page) is not int or type(size) is not int or page < 1 or not 1 <= size <= 100:
        raise ValueError("Invalid pagination")
    async with factory() as work:
        await _actor(work.sessions, actor, "session.read")
        return await work.sessions.page(actor.user_id, page, size)


async def revoke_own_session(
    factory: Callable[[], SelfWork],
    security: SessionSecurity,
    *,
    actor: ActorReference,
    target: UUID,
    credential: str | None = None,
    csrf: str = "",
    origin: str = "",
) -> None:
    if target == actor.session_id:
        security.check_origin(origin)
        if credential is None:
            raise AuthenticationFailed
        secret = security.parse_refresh(credential)
    async with factory() as work:
        await _actor(work.sessions, actor, "session.revoke", temporary=target == actor.session_id)
        located = await work.sessions.find_session(target)
        if located is None or located.user_id != actor.user_id:
            raise IdentityNotFound
        session = await work.sessions.lock_session(target)
        if session is None or session.user_id != actor.user_id:
            raise IdentityNotFound
        if target == actor.session_id:
            await _check(work, security, actor, secret, csrf, lock=True, allow_temporary=True)
        if session.revoked_at is None:
            now = datetime.now(UTC)
            await work.sessions.revoke(target, now, "self_revoke")
            await work.sessions.audit(actor.user_id, target, "session.revoke", now)
            await work.commit()
