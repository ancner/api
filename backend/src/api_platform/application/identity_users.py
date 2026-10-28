"""Fixed roles, visible user metadata and controlled account creation."""

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from api_platform.application.identity_sessions import AuthenticationServiceBusy
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    IdentityNotFound,
    IdentityReauthenticationRequired,
    TokenSession,
    TokenUser,
    _actor,
)
from api_platform.application.reauthentication_policy import reauthentication_required
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.identity import InvalidPassword, normalize_username


class IdentityConflict(ValueError):
    def __init__(self) -> None:
        super().__init__("Identity conflict")


class LastAdminRequired(IdentityConflict):
    pass


class DevicePrincipalManaged(IdentityConflict):
    pass


class InvalidUserRequest(ValueError):
    def __init__(self) -> None:
        super().__init__("Invalid user request")


@dataclass(frozen=True)
class FixedRole:
    id: UUID
    code: str
    principal_type: str


@dataclass(frozen=True)
class UserMetadata:
    id: UUID
    username: str
    display_name: str
    principal_type: str
    role_code: str
    status: str
    must_change_password: bool
    created_at: datetime
    updated_at: datetime
    device_managed: bool = False


@dataclass(frozen=True)
class CreatedUser:
    metadata: UserMetadata
    temporary_password: str | None = field(repr=False)
    password_expires_at: datetime | None


class UserRepository(Protocol):
    async def user(self, user_id: UUID, *, lock: bool = False) -> TokenUser | None: ...
    async def session(self, session_id: UUID, *, lock: bool = False) -> TokenSession | None: ...
    async def roles(self) -> list[FixedRole]: ...
    async def role(self, code: str) -> FixedRole | None: ...
    async def metadata(self, user_id: UUID, viewer: TokenUser) -> UserMetadata | None: ...
    async def page(
        self, viewer: TokenUser, page: int, size: int
    ) -> tuple[list[UserMetadata], int]: ...
    async def guard(self) -> None: ...
    async def lock_sessions(self, user_ids: list[UUID]) -> None: ...
    async def available_admins(self) -> int: ...
    async def change(
        self,
        target: UUID,
        action: str,
        value: str | FixedRole | None,
        encoded: str | None,
        expires: datetime | None,
        now: datetime,
        invalidate: bool,
        revoke_tokens: bool,
    ) -> None: ...
    async def create(
        self, user: UserMetadata, role: FixedRole, encoded: str | None, expires: datetime | None
    ) -> None: ...
    async def audit(
        self, actor: UUID, target: UUID, action: str, now: datetime, request_id: str | None
    ) -> None: ...


class UserWork(UnitOfWork, Protocol):
    @property
    def users(self) -> UserRepository: ...


class UserPasswords(Protocol):
    async def hash(self, password: str, username: str) -> str: ...


async def _owner(
    repo: UserRepository, actor: ActorReference, action: str, *, lock: bool = False
) -> tuple[TokenUser, TokenSession]:
    user = await repo.user(actor.user_id, lock=lock)
    session = await repo.session(actor.session_id, lock=lock)
    owner = _actor(user, session, action, datetime.now(UTC))
    assert session is not None
    return owner, session


def _grant(owner: TokenUser, session: TokenSession, role: FixedRole) -> None:
    if owner.role != "super_admin" and not (
        owner.role == "admin" and role.code in {"user", "api_user"}
    ):
        raise IdentityForbidden
    now = datetime.now(UTC)
    if (
        role.code in {"admin", "super_admin"}
        and reauthentication_required()
        and (
            session.reauthenticated_at is None
            or not now - timedelta(minutes=5) <= session.reauthenticated_at <= now
        )
    ):
        raise IdentityReauthenticationRequired


async def visible_roles(
    factory: Callable[[], UserWork], actor: ActorReference
) -> list[dict[str, object]]:
    async with factory() as work:
        owner, _ = await _owner(work.users, actor, "user.read", lock=True)
        roles = await work.users.roles()
        visible = [
            role
            for role in roles
            if owner.role == "super_admin"
            or role.code == owner.role
            or (owner.role == "admin" and role.code in {"user", "api_user"})
        ]
        return [
            {
                "code": role.code,
                "principal_type": role.principal_type,
                "assignable": "user.create" in owner.permissions
                and (
                    owner.role == "super_admin"
                    or (owner.role == "admin" and role.code in {"user", "api_user"})
                ),
                "requires_reauthentication": role.code in {"admin", "super_admin"},
            }
            for role in visible
        ]


async def creation_preflight(factory: Callable[[], UserWork], actor: ActorReference) -> None:
    async with factory() as work:
        await _owner(work.users, actor, "user.create")


async def visible_users(
    factory: Callable[[], UserWork], actor: ActorReference, *, page: int = 1, size: int = 20
) -> tuple[list[UserMetadata], int]:
    if type(page) is not int or type(size) is not int or page < 1 or not 1 <= size <= 100:
        raise InvalidUserRequest
    async with factory() as work:
        owner, _ = await _owner(work.users, actor, "user.read", lock=True)
        return await work.users.page(owner, page, size)


async def visible_user(
    factory: Callable[[], UserWork], actor: ActorReference, target: UUID
) -> UserMetadata:
    async with factory() as work:
        owner, _ = await _owner(work.users, actor, "user.read", lock=True)
        target_user = await work.users.metadata(target, owner)
        if target_user is None:
            raise IdentityNotFound
        return target_user


async def create_user(
    factory: Callable[[], UserWork],
    passwords: UserPasswords,
    *,
    actor: ActorReference,
    username: str,
    display_name: str,
    role_code: str,
    request_id: str | None = None,
) -> CreatedUser:
    try:
        canonical = normalize_username(username)
    except ValueError:
        raise InvalidUserRequest from None
    if (
        not 1 <= len(display_name) <= 100
        or not display_name.strip()
        or role_code not in {"super_admin", "admin", "user", "api_user"}
    ):
        raise InvalidUserRequest
    async with factory() as work:
        owner, session = await _owner(work.users, actor, "user.create")
        role = await work.users.role(role_code)
        if role is None:
            raise InvalidUserRequest
        _grant(owner, session, role)
    temporary, encoded = None, None
    if role.principal_type == "human":
        temporary, encoded = await _temporary(passwords, canonical)
    async with factory() as work:
        await work.users.guard()
        owner, session = await _owner(work.users, actor, "user.create", lock=True)
        _grant(owner, session, role)
        now = datetime.now(UTC)
        expires = now + timedelta(hours=24) if temporary is not None else None
        user = UserMetadata(
            uuid4(),
            canonical,
            display_name,
            role.principal_type,
            role.code,
            "active",
            temporary is not None,
            now,
            now,
        )
        await work.users.create(user, role, encoded, expires)
        await work.users.audit(owner.state.id, user.id, "user.create", now, request_id)
        await work.commit()
    return CreatedUser(user, temporary, expires)


def _recent(session: TokenSession) -> None:
    if not reauthentication_required():
        return
    now = datetime.now(UTC)
    if session.reauthenticated_at is None or not (
        now - timedelta(minutes=5) <= session.reauthenticated_at <= now
    ):
        raise IdentityReauthenticationRequired


async def _target(
    repo: UserRepository, actor: ActorReference, target_id: UUID, action: str
) -> tuple[TokenUser, TokenUser, UserMetadata]:
    owner, session = await _owner(repo, actor, action)
    # Visibility is checked before target-specific restrictions to hide privileged accounts.
    meta = await repo.metadata(target_id, owner)
    if meta is None:
        raise IdentityNotFound
    target = await repo.user(meta.id)
    assert target is not None
    if owner.role == "admin" and meta.role_code not in {"user", "api_user"}:
        raise IdentityForbidden
    if target.device_managed:
        raise DevicePrincipalManaged()
    if action == "user.password.reset":
        if meta.id == owner.state.id or meta.principal_type != "human":
            raise IdentityForbidden
        _recent(session)
    elif meta.role_code in {"admin", "super_admin"}:
        _recent(session)
    return owner, target, meta


async def mutation_preflight(
    factory: Callable[[], UserWork], actor: ActorReference, target: UUID, action: str
) -> None:
    async with factory() as work:
        await _target(work.users, actor, target, action)


async def _temporary(passwords: UserPasswords, username: str) -> tuple[str, str]:
    for _ in range(5):
        value = secrets.token_urlsafe(32)
        try:
            return value, await passwords.hash(value, username)
        except InvalidPassword:
            continue
    raise AuthenticationServiceBusy


async def mutate_user(
    factory: Callable[[], UserWork],
    passwords: UserPasswords,
    *,
    actor: ActorReference,
    target: UUID,
    action: str,
    value: str | None,
    request_id: str | None = None,
) -> CreatedUser:
    if action not in {"user.status.update", "user.role.update", "user.password.reset"}:
        raise InvalidUserRequest
    role = None
    async with factory() as work:
        owner, snapshot, meta = await _target(work.users, actor, target, action)
        if action == "user.status.update" and value not in {"active", "disabled"}:
            raise InvalidUserRequest
        if action == "user.role.update":
            role = await work.users.role(value or "")
            if role is None:
                raise InvalidUserRequest
            _, session = await _owner(work.users, actor, action)
            _grant(owner, session, role)
    converting = role is not None and role.principal_type != meta.principal_type
    needs_password = action == "user.password.reset" or (
        converting and role is not None and role.principal_type == "human"
    )
    temporary, encoded = None, None
    if needs_password:
        temporary, encoded = await _temporary(passwords, meta.username)
    async with factory() as work:
        repo = work.users
        await repo.guard()
        for user_id in sorted({actor.user_id, target}):
            await repo.user(user_id, lock=True)
        await repo.lock_sessions(sorted({actor.user_id, target}))
        owner, current, meta = await _target(repo, actor, target, action)
        if (needs_password or role is not None) and (
            current.state != snapshot.state or current.role != snapshot.role
        ):
            # Never overwrite a password/state changed during computation or reissue its secret.
            raise IdentityConflict
        if role is not None:
            _, session = await _owner(repo, actor, action)
            _grant(owner, session, role)
        if (action == "user.status.update" and value == meta.status) or (
            role is not None and role.code == meta.role_code
        ):
            return CreatedUser(meta, None, None)
        available = (
            current.role == "super_admin"
            and current.state.status == "active"
            and current.state.principal_type == "human"
            and not current.state.must_change_password
        )
        removing = (
            value == "disabled"
            if action == "user.status.update"
            else role.code != "super_admin"
            if role is not None
            else needs_password
        )
        if available and removing and await repo.available_admins() <= 1:
            raise LastAdminRequired
        now = datetime.now(UTC)
        expires = now + timedelta(hours=24) if temporary is not None else None
        invalidate = action in {"user.status.update", "user.password.reset"} or converting
        revoke_tokens = (action == "user.status.update" and value == "disabled") or converting
        await repo.change(
            target,
            action,
            role if role is not None else value,
            encoded,
            expires,
            now,
            invalidate,
            revoke_tokens,
        )
        await repo.audit(actor.user_id, target, action, now, request_id)
        result = await repo.metadata(target, owner)
        assert result is not None
        await work.commit()
    return CreatedUser(result, temporary, expires)
