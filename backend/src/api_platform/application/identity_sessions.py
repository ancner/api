"""Session use cases. Repositories never commit; transport protections are mandatory ports."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from api_platform.application.transactions import UnitOfWork


class AuthenticationFailed(ValueError):
    def __init__(self) -> None:
        super().__init__("Authentication failed")


class AuthenticationCsrfFailed(AuthenticationFailed):
    """Publicly generic, distinct for the approved HTTP 403/CSRF mapping."""


class AuthenticationRateLimited(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Authentication rate limit exceeded")


class AuthenticationLimiterUnavailable(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Authentication unavailable")


class AuthenticationServiceBusy(AuthenticationLimiterUnavailable):
    """Bounded password work has no available capacity."""


@dataclass(frozen=True)
class SessionUser:
    id: UUID
    principal_type: str
    status: str
    auth_epoch: int
    must_change_password: bool
    password_expires_at: datetime | None


@dataclass(frozen=True)
class SessionState:
    id: UUID
    user_id: UUID
    auth_epoch: int
    csrf_nonce: bytes = field(repr=False)
    idle_expires_at: datetime
    absolute_expires_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True)
class RefreshState:
    id: UUID
    session_id: UUID
    digest: bytes = field(repr=False)
    expires_at: datetime
    consumed_at: datetime | None


@dataclass(frozen=True)
class RefreshSecret:
    id: UUID
    digest: bytes = field(repr=False)
    value: str = field(repr=False)


@dataclass(frozen=True)
class SessionTokens:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    session_id: UUID
    refresh_expires_at: datetime
    must_change_password: bool


class SessionRepository(Protocol):
    async def find_refresh(self, credential_id: UUID) -> RefreshState | None: ...
    async def find_session(self, session_id: UUID) -> SessionState | None: ...
    async def find_user(self, user_id: UUID) -> SessionUser | None: ...
    async def lock_user(self, user_id: UUID) -> SessionUser | None: ...
    async def lock_session(self, session_id: UUID) -> SessionState | None: ...
    async def lock_refresh(self, credential_id: UUID) -> RefreshState | None: ...
    async def rotate(
        self,
        old: RefreshState,
        new: RefreshSecret,
        session: SessionState,
        now: datetime,
        expires_at: datetime,
    ) -> None: ...
    async def revoke(self, session_id: UUID, now: datetime, reason: str) -> None: ...
    async def audit(self, user_id: UUID, session_id: UUID, action: str, now: datetime) -> None: ...


class SessionWork(UnitOfWork, Protocol):
    @property
    def sessions(self) -> SessionRepository: ...


class SessionSecurity(Protocol):
    def parse_refresh(self, value: str) -> RefreshSecret: ...
    def new_refresh(self) -> RefreshSecret: ...
    def matches(self, supplied: RefreshSecret, expected: bytes) -> bool: ...
    def check_origin(self, origin: str) -> None: ...
    def check_csrf(self, session: SessionState, supplied: str) -> None: ...
    def issue_access(self, user_id: UUID, session_id: UUID) -> str: ...
    def csrf_value(self, session: SessionState) -> str: ...


class RefreshLimiter(Protocol):
    """Must atomically enforce approved session/IP limits; failure must reject the request."""

    async def check_ip(self, client_address: str) -> None: ...
    async def check_session(self, session_id: UUID) -> None: ...


def _valid_user(user: SessionUser, now: datetime) -> bool:
    return (
        user.status == "active"
        and user.principal_type == "human"
        and (user.password_expires_at is None or user.password_expires_at > now)
    )


def _valid_session(user: SessionUser, session: SessionState, now: datetime) -> bool:
    return (
        _valid_user(user, now)
        and session.user_id == user.id
        and session.auth_epoch == user.auth_epoch
        and session.revoked_at is None
        and session.idle_expires_at > now
        and session.absolute_expires_at > now
    )


async def _locate(
    factory: Callable[[], SessionWork], secret: RefreshSecret, security: SessionSecurity
) -> SessionState:
    # Discovery transaction closes before Redis or write locks.
    async with factory() as work:
        credential = await work.sessions.find_refresh(secret.id)
        if credential is None or not security.matches(secret, credential.digest):
            raise AuthenticationFailed
        session = await work.sessions.find_session(credential.session_id)
        if session is None:
            raise AuthenticationFailed
    return session


async def _locked(
    repository: SessionRepository,
    located: SessionState,
    secret: RefreshSecret,
    security: SessionSecurity,
) -> tuple[SessionUser, SessionState, RefreshState]:
    # Global lock order: user -> session -> credential. Never use identity_guard here.
    user = await repository.lock_user(located.user_id)
    session = await repository.lock_session(located.id)
    credential = await repository.lock_refresh(secret.id)
    if (
        user is None
        or session is None
        or credential is None
        or session.user_id != user.id
        or credential.session_id != session.id
        or not security.matches(secret, credential.digest)
    ):
        raise AuthenticationFailed
    return user, session, credential


async def refresh_session(
    factory: Callable[[], SessionWork],
    security: SessionSecurity,
    limiter: RefreshLimiter,
    *,
    refresh_token: str,
    origin: str,
    csrf_token: str,
    client_address: str,
    ip_limit_checked: bool = False,
) -> SessionTokens:
    security.check_origin(origin)
    # The HTTP adapter may have already gated its read-only CSRF preflight.
    # Other callers retain the safe default; this flag is never client input.
    if not ip_limit_checked:
        await limiter.check_ip(client_address)
    secret = security.parse_refresh(refresh_token)
    located = await _locate(factory, secret, security)
    security.check_csrf(located, csrf_token)
    await limiter.check_session(located.id)
    result: SessionTokens | None = None
    async with factory() as work:
        repository = work.sessions
        user, session, credential = await _locked(repository, located, secret, security)
        now = datetime.now(UTC)
        security.check_csrf(session, csrf_token)
        if not _valid_session(user, session, now):
            raise AuthenticationFailed
        # An expired consumed credential still proves replay of a live session.
        if credential.consumed_at is not None:
            await repository.revoke(session.id, now, "refresh_replay")
            await repository.audit(user.id, session.id, "session.refresh_replay", now)
        else:
            if credential.expires_at <= now:
                raise AuthenticationFailed
            expires = min(now + timedelta(hours=24), session.absolute_expires_at)
            replacement = security.new_refresh()
            await repository.rotate(credential, replacement, session, now, expires)
            await repository.audit(user.id, session.id, "session.refresh", now)
            # Signing failure rolls back the entire rotation. Never expose before commit.
            result = SessionTokens(
                security.issue_access(user.id, session.id),
                replacement.value,
                session.id,
                expires,
                user.must_change_password,
            )
        await work.commit()
    # Raising inside the replay transaction would undo the revocation.
    if result is None:
        raise AuthenticationFailed
    return result


async def logout_session(
    factory: Callable[[], SessionWork],
    security: SessionSecurity,
    *,
    refresh_token: str,
    origin: str,
    csrf_token: str,
) -> None:
    # Logout deliberately has no Redis dependency. Possession + Origin/CSRF still mandatory.
    security.check_origin(origin)
    secret = security.parse_refresh(refresh_token)
    located = await _locate(factory, secret, security)
    security.check_csrf(located, csrf_token)
    async with factory() as work:
        user, session, _ = await _locked(work.sessions, located, secret, security)
        security.check_csrf(session, csrf_token)
        if session.revoked_at is None:
            now = datetime.now(UTC)
            await work.sessions.revoke(session.id, now, "logout")
            await work.sessions.audit(user.id, session.id, "session.logout", now)
            await work.commit()


async def validate_access_session(
    factory: Callable[[], SessionWork],
    *,
    user_id: UUID,
    session_id: UUID,
) -> SessionUser:
    """After cryptographic JWT validation, load current DB facts on every request.

    This validates identity only. RBAC and temporary-password use-case restrictions
    remain separate authorization requirements; mutations must recheck under locks.
    """
    async with factory() as work:
        user = await work.sessions.find_user(user_id)
        session = await work.sessions.find_session(session_id)
        if user is None or session is None or not _valid_session(user, session, datetime.now(UTC)):
            raise AuthenticationFailed
    return user


async def current_session_context(
    factory: Callable[[], SessionWork],
    security: SessionSecurity,
    *,
    refresh_token: str,
    origin: str,
) -> tuple[str, int]:
    """Read-only bootstrap: consumed credentials reject without revoking the family."""
    security.check_origin(origin)
    secret = security.parse_refresh(refresh_token)
    async with factory() as work:
        credential = await work.sessions.find_refresh(secret.id)
        if credential is None or not security.matches(secret, credential.digest):
            raise AuthenticationFailed
        session = await work.sessions.find_session(credential.session_id)
        if session is None:
            raise AuthenticationFailed
        user = await work.sessions.find_user(session.user_id)
        now = datetime.now(UTC)
        if (
            user is None
            or credential.consumed_at is not None
            or credential.expires_at <= now
            or not _valid_session(user, session, now)
        ):
            raise AuthenticationFailed
        expiry = min(credential.expires_at, session.idle_expires_at, session.absolute_expires_at)
        return security.csrf_value(session), max(0, int((expiry - now).total_seconds()))


async def check_session_csrf(
    factory: Callable[[], SessionWork],
    security: SessionSecurity,
    *,
    refresh_token: str,
    csrf_token: str,
    origin: str,
) -> None:
    """Read-only protocol preflight; write use cases repeat verification under locks."""
    security.check_origin(origin)
    secret = security.parse_refresh(refresh_token)
    session = await _locate(factory, secret, security)
    security.check_csrf(session, csrf_token)
