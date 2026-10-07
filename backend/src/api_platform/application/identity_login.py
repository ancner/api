"""Prelogin and password login orchestration; no transport, SQL, or Redis dependencies."""

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from api_platform.application.identity_sessions import (
    AuthenticationFailed,
    RefreshSecret,
    SessionRepository,
    SessionSecurity,
    SessionState,
    SessionTokens,
    SessionUser,
    SessionWork,
)
from api_platform.domain.identity import normalize_username


@dataclass(frozen=True)
class PreloginContext:
    prelogin_token: str = field(repr=False)
    csrf_token: str = field(repr=False)
    expires_in: int = 300


class PreloginStore(Protocol):
    async def create(self) -> PreloginContext: ...
    async def consume(self, prelogin_token: str, csrf_token: str) -> None: ...


@dataclass(frozen=True)
class LoginUser:
    state: SessionUser
    username: str
    password_hash: str | None = field(repr=False)


class LoginRepository(SessionRepository, Protocol):
    async def login_user(self, user_id: UUID, *, lock: bool = False) -> LoginUser | None: ...
    async def reauthenticate(self, session_id: UUID, now: datetime) -> None: ...
    async def find_login(self, username: str) -> LoginUser | None: ...
    async def lock_login(self, username: str) -> LoginUser | None: ...
    async def create_session(
        self,
        session: SessionState,
        refresh: RefreshSecret,
        now: datetime,
    ) -> None: ...
    async def rehash(self, user: LoginUser, encoded: str, now: datetime) -> None: ...


class LoginWork(SessionWork, Protocol):
    @property
    def sessions(self) -> LoginRepository: ...


class LoginPasswords(Protocol):
    async def verify(self, password: str, encoded: str) -> bool: ...
    async def rehash(self, password: str) -> str: ...
    def needs_rehash(self, encoded: str) -> bool: ...


class LoginLimiter(Protocol):
    async def check_ip(self, client_address: str) -> None: ...
    async def check_username(self, username: str) -> None: ...
    async def failed(self, username: str) -> None: ...


async def create_prelogin_context(
    security: SessionSecurity,
    store: PreloginStore,
    *,
    origin: str,
) -> PreloginContext:
    security.check_origin(origin)
    return await store.create()


async def login(
    factory: Callable[[], LoginWork],
    security: SessionSecurity,
    passwords: LoginPasswords,
    store: PreloginStore,
    limiter: LoginLimiter,
    *,
    dummy_hash: str,
    username: str,
    password: str,
    prelogin_token: str,
    csrf_token: str,
    origin: str,
    client_address: str,
) -> tuple[SessionTokens, str]:
    security.check_origin(origin)
    await limiter.check_ip(client_address)
    # A valid context is consumed even when the password subsequently fails.
    await store.consume(prelogin_token, csrf_token)
    try:
        canonical = normalize_username(username)
    except ValueError:
        raise AuthenticationFailed from None
    await limiter.check_username(canonical)
    async with factory() as work:
        snapshot = await work.sessions.find_login(canonical)
    encoded = snapshot.password_hash if snapshot and snapshot.password_hash else dummy_hash
    verified = await passwords.verify(password, encoded)
    if snapshot is None or snapshot.password_hash is None or not verified:
        await limiter.failed(canonical)
        raise AuthenticationFailed
    # Password work, including any policy-compatible rehash, completes before user lock.
    replacement = None
    if passwords.needs_rehash(encoded):
        replacement = await passwords.rehash(password)
    try:
        async with factory() as work:
            current = await work.sessions.lock_login(canonical)
            now = datetime.now(UTC)
            if (
                current is None
                or current.state.id != snapshot.state.id
                or current.password_hash != encoded
                or current.state.auth_epoch != snapshot.state.auth_epoch
                or current.state.status != "active"
                or current.state.principal_type != "human"
                or (
                    current.state.password_expires_at is not None
                    and current.state.password_expires_at <= now
                )
            ):
                raise AuthenticationFailed
            session = SessionState(
                uuid4(),
                current.state.id,
                current.state.auth_epoch,
                secrets.token_bytes(32),
                now + timedelta(hours=24),
                now + timedelta(days=7),
                None,
            )
            refresh = security.new_refresh()
            if replacement is not None:
                await work.sessions.rehash(current, replacement, now)
            await work.sessions.create_session(session, refresh, now)
            await work.sessions.audit(current.state.id, session.id, "session.login", now)
            result = SessionTokens(
                security.issue_access(current.state.id, session.id),
                refresh.value,
                session.id,
                session.idle_expires_at,
                current.state.must_change_password,
            )
            csrf = security.csrf_value(session)
            await work.commit()
    except AuthenticationFailed:
        # Redis must never be called while holding a user/session row lock.
        await limiter.failed(canonical)
        raise
    return result, csrf
