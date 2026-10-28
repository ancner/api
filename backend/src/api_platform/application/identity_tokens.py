"""API credentials and token-management boundaries; no HTTP or storage dependencies."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from api_platform.application.identity_sessions import (
    AuthenticationFailed,
    SessionState,
    SessionUser,
    _valid_session,
)
from api_platform.application.reauthentication_policy import reauthentication_required
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.task_rules import TASK_MACHINE_ACTIONS


class IdentityForbidden(ValueError):
    def __init__(self) -> None:
        super().__init__("Permission denied")


class IdentityNotFound(ValueError):
    def __init__(self) -> None:
        super().__init__("Resource not found")


class IdentityReauthenticationRequired(IdentityForbidden):
    pass


class IdentityPasswordChangeRequired(IdentityForbidden):
    pass


@dataclass(frozen=True)
class TokenUser:
    state: SessionUser
    role: str
    permissions: frozenset[str]
    machine_permissions: frozenset[str]
    device_managed: bool = False


@dataclass(frozen=True)
class ActorReference:
    user_id: UUID
    session_id: UUID


@dataclass(frozen=True)
class TokenSession:
    state: SessionState
    reauthenticated_at: datetime | None


@dataclass(frozen=True)
class TokenMetadata:
    id: UUID
    user_id: UUID
    name: str
    created_at: datetime
    expires_at: datetime
    created_by: UUID
    revoked_at: datetime | None
    scopes: frozenset[str]
    revealable: bool = False


@dataclass(frozen=True)
class SealedToken:
    """Encrypted copy of the token text (see infrastructure.token_vault)."""

    key_id: str
    nonce: bytes = field(repr=False)
    ciphertext: bytes = field(repr=False)


@dataclass(frozen=True)
class StoredToken:
    metadata: TokenMetadata
    digest: bytes = field(repr=False)
    sealed: SealedToken | None = field(default=None, repr=False)


@dataclass(frozen=True)
class IssuedToken:
    metadata: TokenMetadata
    token: str = field(repr=False)


@dataclass(frozen=True)
class TokenSecret:
    id: UUID
    digest: bytes = field(repr=False)
    value: str = field(repr=False)


@dataclass(frozen=True)
class TokenIdentity:
    user_id: UUID
    token_id: UUID
    principal_type: str
    role: str
    permissions: frozenset[str]
    device_managed: bool = False


class TokenRepository(Protocol):
    async def page(
        self, user_id: UUID, page: int, page_size: int
    ) -> tuple[list[TokenMetadata], int]: ...
    async def user(self, user_id: UUID, *, lock: bool = False) -> TokenUser | None: ...
    async def session(self, session_id: UUID, *, lock: bool = False) -> TokenSession | None: ...
    async def token(self, token_id: UUID, *, lock: bool = False) -> StoredToken | None: ...
    async def create(self, token: StoredToken) -> None: ...
    async def revoke(self, token_id: UUID, now: datetime) -> None: ...
    async def audit(
        self, actor: UUID, target: UUID, action: str, now: datetime, request_id: str | None
    ) -> None: ...


class TokenWork(UnitOfWork, Protocol):
    @property
    def tokens(self) -> TokenRepository: ...


class TokenVault(Protocol):
    def seal(self, token_id: UUID, value: str) -> SealedToken: ...
    def unseal(self, token_id: UUID, sealed: SealedToken) -> str | None: ...


class TokenSecurity(Protocol):
    def parse(self, value: str) -> TokenSecret: ...
    def new(self) -> TokenSecret: ...
    def matches(self, secret: TokenSecret, digest: bytes) -> bool: ...


class TokenLimiter(Protocol):
    async def check(self, token_id: UUID) -> None: ...


def _actor(
    user: TokenUser | None, session: TokenSession | None, action: str, now: datetime
) -> TokenUser:
    if user is None or session is None or not _valid_session(user.state, session.state, now):
        raise AuthenticationFailed
    if user.state.must_change_password:
        raise IdentityPasswordChangeRequired
    if action not in user.permissions:
        raise IdentityForbidden
    return user


async def _locked(
    repo: TokenRepository, actor: ActorReference, target_id: UUID, action: str
) -> tuple[TokenUser, TokenUser, TokenSession]:
    # No global guard: sorted users -> actor session -> token is the approved order.
    parties = {
        identifier: await repo.user(identifier, lock=True)
        for identifier in sorted({actor.user_id, target_id})
    }
    session = await repo.session(actor.session_id, lock=True)
    owner = _actor(parties[actor.user_id], session, action, datetime.now(UTC))
    assert session is not None
    target = parties[target_id]
    if target is None:
        raise IdentityNotFound
    return owner, target, session


def _scope(actor: TokenUser, target: TokenUser, action: str) -> None:
    if target.device_managed and action in {"token.issue", "token.revoke"}:
        if (
            actor.role != "super_admin"
            or actor.state.principal_type != "human"
            or "device.manage" not in actor.permissions
        ):
            raise IdentityForbidden()
    if actor.state.id == target.state.id:
        return
    # Preserve the same result as an unknown target for identities outside visibility.
    if actor.role == "user" or (actor.role == "admin" and target.role not in {"user", "api_user"}):
        raise IdentityNotFound
    if actor.role == "super_admin":
        if action == "token.revoke" or target.state.principal_type == "machine":
            return
    if actor.role == "admin" and target.role in {"user", "api_user"}:
        if action == "token.revoke" or target.state.principal_type == "machine":
            return
    raise IdentityForbidden


def _delegation_reauthentication(
    actor: TokenUser, target: TokenUser, session: TokenSession, now: datetime
) -> None:
    if (
        reauthentication_required()
        and actor.state.id != target.state.id
        and target.state.principal_type == "machine"
        and (
            session.reauthenticated_at is None
            or not now - timedelta(minutes=5) <= session.reauthenticated_at <= now
        )
    ):
        raise IdentityReauthenticationRequired


async def issue_token(
    factory: Callable[[], TokenWork],
    security: TokenSecurity,
    *,
    actor: ActorReference,
    target_id: UUID,
    name: str,
    scopes: frozenset[str],
    expires_in_days: int = 30,
    presence_enabled: bool = False,
    tasks_enabled: bool = False,
    request_id: str | None = None,
    vault: TokenVault | None = None,
) -> IssuedToken:
    if (
        not isinstance(name, str)
        or not 1 <= len(name) <= 100
        or not name.strip()
        or type(expires_in_days) is not int
        or not 1 <= expires_in_days <= 90
        or not scopes
        or any(not isinstance(scope, str) for scope in scopes)
    ):
        raise ValueError("Invalid token request")
    async with factory() as work:
        owner, target, session = await _locked(work.tokens, actor, target_id, "token.issue")
        now = datetime.now(UTC)
        _scope(owner, target, "token.issue")
        if target.state.status != "active":
            raise IdentityForbidden
        _delegation_reauthentication(owner, target, session, now)
        if "device.heartbeat" in scopes and (
            not presence_enabled
            or not target.device_managed
            or target.state.principal_type != "machine"
            or target.role != "api_user"
            or owner.role != "super_admin"
            or "device.manage" not in owner.permissions
        ):
            raise IdentityForbidden
        if scopes & TASK_MACHINE_ACTIONS and (
            not tasks_enabled
            or not target.device_managed
            or target.state.principal_type != "machine"
            or target.role != "api_user"
            or owner.role != "super_admin"
            or "device.manage" not in owner.permissions
        ):
            raise IdentityForbidden
        permitted = target.permissions & target.machine_permissions & owner.permissions
        if not scopes <= permitted:
            raise IdentityForbidden
        secret = security.new()
        metadata = TokenMetadata(
            secret.id,
            target_id,
            name,
            now,
            now + timedelta(days=expires_in_days),
            owner.state.id,
            None,
            scopes,
            vault is not None,
        )
        sealed = vault.seal(secret.id, secret.value) if vault is not None else None
        await work.tokens.create(StoredToken(metadata, secret.digest, sealed))
        await work.tokens.audit(owner.state.id, secret.id, "token.issue", now, request_id)
        await work.commit()
    return IssuedToken(metadata, secret.value)


async def reveal_token(
    factory: Callable[[], TokenWork],
    vault: TokenVault | None,
    *,
    actor: ActorReference,
    target_id: UUID,
    token_id: UUID,
    request_id: str | None = None,
) -> str:
    """Return the original text of a still-valid token. Super administrators only; audited."""
    async with factory() as work:
        owner, target, session = await _locked(work.tokens, actor, target_id, "token.read")
        _scope(owner, target, "token.read")
        if owner.role != "super_admin" or owner.state.principal_type != "human":
            raise IdentityForbidden
        now = datetime.now(UTC)
        if reauthentication_required() and (
            session.reauthenticated_at is None
            or not now - timedelta(minutes=5) <= session.reauthenticated_at <= now
        ):
            raise IdentityReauthenticationRequired
        token = await work.tokens.token(token_id)
        if (
            vault is None
            or token is None
            or token.sealed is None
            or token.metadata.user_id != target_id
            or token.metadata.revoked_at is not None
            or token.metadata.expires_at <= now
        ):
            raise IdentityNotFound
        value = vault.unseal(token_id, token.sealed)
        if value is None:
            raise IdentityNotFound
        await work.tokens.audit(owner.state.id, token_id, "token.reveal", now, request_id)
        await work.commit()
    return value


async def revoke_token(
    factory: Callable[[], TokenWork],
    *,
    actor: ActorReference,
    target_id: UUID,
    token_id: UUID,
    request_id: str | None = None,
) -> None:
    async with factory() as work:
        owner, target, session = await _locked(work.tokens, actor, target_id, "token.revoke")
        _scope(owner, target, "token.revoke")
        _delegation_reauthentication(owner, target, session, datetime.now(UTC))
        token = await work.tokens.token(token_id, lock=True)
        if token is None or token.metadata.user_id != target_id:
            raise IdentityNotFound
        now = datetime.now(UTC)
        if token.metadata.revoked_at is None:
            await work.tokens.revoke(token_id, now)
            await work.tokens.audit(owner.state.id, token_id, "token.revoke", now, request_id)
            await work.commit()


async def authenticate_token(
    factory: Callable[[], TokenWork], security: TokenSecurity, limiter: TokenLimiter, *, value: str
) -> TokenIdentity:
    secret = security.parse(value)
    async with factory() as work:
        token = await work.tokens.token(secret.id)
        if token is None or not security.matches(secret, token.digest):
            raise AuthenticationFailed
        user = await work.tokens.user(token.metadata.user_id)
        now = datetime.now(UTC)
        if (
            user is None
            or user.state.status != "active"
            or token.metadata.revoked_at is not None
            or token.metadata.created_at > now
            or token.metadata.expires_at <= now
        ):
            raise AuthenticationFailed
        effective = token.metadata.scopes & user.permissions & user.machine_permissions
        if (
            not user.device_managed
            or user.state.principal_type != "machine"
            or user.role != "api_user"
        ):
            effective -= frozenset({"device.heartbeat"}) | TASK_MACHINE_ACTIONS
        identity = TokenIdentity(
            user.state.id,
            secret.id,
            user.state.principal_type,
            user.role,
            effective,
            user.device_managed,
        )
    # Redis is not called while holding a database transaction or row locks.
    await limiter.check(secret.id)
    return identity


def require_token_permission(identity: TokenIdentity, action: str) -> None:
    if action not in identity.permissions:
        raise IdentityForbidden


async def list_tokens(
    factory: Callable[[], TokenWork],
    *,
    actor: ActorReference,
    target_id: UUID,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[TokenMetadata], int]:
    if type(page) is not int or type(page_size) is not int or page < 1 or not 1 <= page_size <= 100:
        raise ValueError("Invalid pagination")
    async with factory() as work:
        # Short user/session locks keep authorization and the visible list consistent.
        owner, target, _ = await _locked(work.tokens, actor, target_id, "token.read")
        _scope(owner, target, "token.read")
        return await work.tokens.page(target_id, page, page_size)


async def current_user(factory: Callable[[], TokenWork], actor: ActorReference) -> TokenUser:
    async with factory() as work:
        user = await work.tokens.user(actor.user_id)
        session = await work.tokens.session(actor.session_id)
        if (
            user is None
            or session is None
            or not _valid_session(user.state, session.state, datetime.now(UTC))
        ):
            raise AuthenticationFailed
        if "profile.read" not in user.permissions:
            raise IdentityForbidden
        return user
