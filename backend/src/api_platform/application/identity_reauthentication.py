"""Password verification outside locks, followed by same-session atomic revalidation."""

from collections.abc import Callable
from datetime import UTC, datetime

from api_platform.application.identity_login import (
    LoginLimiter,
    LoginPasswords,
    LoginUser,
    LoginWork,
)
from api_platform.application.identity_sessions import (
    AuthenticationFailed,
    RefreshSecret,
    SessionSecurity,
    _valid_session,
)
from api_platform.application.identity_tokens import ActorReference, IdentityPasswordChangeRequired


async def _check(
    work: LoginWork,
    security: SessionSecurity,
    actor: ActorReference,
    secret: RefreshSecret,
    csrf: str,
    *,
    lock: bool = False,
    allow_temporary: bool = False,
) -> LoginUser:
    repo = work.sessions
    user = await repo.login_user(actor.user_id, lock=lock)
    session = await (
        repo.lock_session(actor.session_id) if lock else repo.find_session(actor.session_id)
    )
    credential = await (repo.lock_refresh(secret.id) if lock else repo.find_refresh(secret.id))
    now = datetime.now(UTC)
    if (
        user is None
        or session is None
        or credential is None
        or credential.session_id != actor.session_id
        or not security.matches(secret, credential.digest)
        or credential.consumed_at is not None
        or credential.expires_at <= now
        or not _valid_session(user.state, session, now)
    ):
        raise AuthenticationFailed
    security.check_csrf(session, csrf)
    if user.state.must_change_password and not allow_temporary:
        raise IdentityPasswordChangeRequired
    return user


async def reauthentication_preflight(
    factory: Callable[[], LoginWork],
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
        await _check(work, security, actor, secret, csrf)


async def reauthenticate(
    factory: Callable[[], LoginWork],
    security: SessionSecurity,
    passwords: LoginPasswords,
    limiter: LoginLimiter,
    *,
    actor: ActorReference,
    credential: str,
    csrf: str,
    origin: str,
    peer: str,
    password: str,
    ip_limit_checked: bool = False,
) -> None:
    security.check_origin(origin)
    if not ip_limit_checked:
        await limiter.check_ip(peer)
    secret = security.parse_refresh(credential)
    async with factory() as work:
        snapshot = await _check(work, security, actor, secret, csrf)
    await limiter.check_username(snapshot.username)
    if snapshot.password_hash is None or not await passwords.verify(
        password, snapshot.password_hash
    ):
        await limiter.failed(snapshot.username)
        raise AuthenticationFailed
    # No password calculation or Redis access while a write transaction holds locks.
    async with factory() as work:
        current = await _check(work, security, actor, secret, csrf, lock=True)
        if (
            current.password_hash != snapshot.password_hash
            or current.state.auth_epoch != snapshot.state.auth_epoch
        ):
            raise AuthenticationFailed
        now = datetime.now(UTC)
        await work.sessions.reauthenticate(actor.session_id, now)
        await work.sessions.audit(actor.user_id, actor.session_id, "session.reauthenticate", now)
        await work.commit()
