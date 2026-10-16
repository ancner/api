"""Type catalogue and frozen-definition use cases; authorization and commit live here."""

import hmac
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol
from uuid import UUID, uuid4

from api_platform.application.identity_sessions import AuthenticationFailed, _valid_session
from api_platform.application.identity_tokens import (
    IdentityForbidden,
    IdentityNotFound,
    IdentityPasswordChangeRequired,
    IdentityReauthenticationRequired,
    StoredToken,
    TokenSession,
    TokenUser,
)
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.data_rules import (
    DataPolicy,
    DataValidationError,
    TypeLifecycle,
    validate_type_labels,
)


class DataPolicyChanged(ValueError):
    def __init__(self) -> None:
        super().__init__("Data policy changed")


@dataclass(frozen=True)
class DataActor:
    user_id: UUID
    credential_id: UUID
    token: bool = False
    access_expires_at: datetime | None = None
    digest: bytes = field(default=b"", repr=False)


@dataclass(frozen=True)
class DataType:
    id: UUID
    code: str
    name: str
    status: Literal["draft", "active", "paused"]
    revision: int
    policy: DataPolicy
    creator_id: UUID
    created_at: datetime
    updated_at: datetime
    frozen_at: datetime | None = None
    dedup_key_id: str | None = field(default=None, repr=False)


class DataIdentityRepository(Protocol):
    async def identity(
        self, actor: DataActor
    ) -> tuple[TokenUser | None, TokenSession | StoredToken | None]: ...


class DataTypeRepository(DataIdentityRepository, Protocol):
    async def get(self, identifier: UUID, *, exclusive: bool = False) -> DataType | None: ...
    async def page(self, page: int, size: int) -> tuple[list[DataType], int]: ...
    async def create(self, value: DataType) -> bool: ...
    async def update(self, value: DataType, expected: int) -> bool: ...
    async def audit(
        self, actor: DataActor, value: DataType, action: str, request_id: str
    ) -> None: ...


class DataTypeWork(UnitOfWork, Protocol):
    @property
    def types(self) -> DataTypeRepository: ...


async def authorize(
    repo: DataIdentityRepository,
    actor: DataActor,
    *,
    manage: bool = False,
    action: Literal[
        "data.type.read",
        "data.type.manage",
        "data.submit",
        "data.read",
        "data.payload.read",
        "data.publish.manage",
        "data.claim",
        "data.claim.read",
        "data.claim.payload.read",
    ]
    | None = None,
) -> TokenUser:
    if action not in {
        None,
        "data.type.read",
        "data.type.manage",
        "data.submit",
        "data.read",
        "data.payload.read",
        "data.publish.manage",
        "data.claim",
        "data.claim.read",
        "data.claim.payload.read",
    } or (manage and action not in {None, "data.type.manage"}):
        raise IdentityForbidden()
    user, credential = await repo.identity(actor)
    now = datetime.now(UTC)
    if (
        user is None
        or user.state.id != actor.user_id
        or user.state.status != "active"
        or credential is None
    ):
        raise AuthenticationFailed()
    if actor.token:
        if not isinstance(credential, StoredToken) or (
            credential.metadata.id != actor.credential_id
            or credential.metadata.user_id != user.state.id
            or credential.metadata.revoked_at is not None
            or not credential.metadata.created_at <= now < credential.metadata.expires_at
            or not hmac.compare_digest(actor.digest, credential.digest)
        ):
            raise AuthenticationFailed()
        allowed = user.permissions & user.machine_permissions & credential.metadata.scopes
    else:
        if not isinstance(credential, TokenSession) or (
            credential.state.id != actor.credential_id
            or actor.access_expires_at is None
            or actor.access_expires_at <= now
            or not _valid_session(user.state, credential.state, now)
        ):
            raise AuthenticationFailed()
        allowed = user.permissions
    if user.state.must_change_password:
        raise IdentityPasswordChangeRequired()
    action = action or ("data.type.manage" if manage else "data.type.read")
    manage = action in {"data.type.manage", "data.publish.manage"}
    if action not in allowed or (
        manage
        and (actor.token or user.role != "super_admin" or user.state.principal_type != "human")
    ):
        raise IdentityForbidden()
    if manage or (action in {"data.payload.read", "data.claim.payload.read"} and not actor.token):
        assert isinstance(credential, TokenSession)
        checked = credential.reauthenticated_at
        if checked is None or checked > now or now - checked >= timedelta(minutes=5):
            raise IdentityReauthenticationRequired()
    return user


class DataTypeService:
    def __init__(self, factory: Callable[[], DataTypeWork], active_dedup_key_id: str) -> None:
        self._factory, self._active_dedup_key_id = factory, active_dedup_key_id

    async def page(self, actor: DataActor, page: int, size: int) -> tuple[list[DataType], int]:
        if type(page) is not int or type(size) is not int or page < 1 or not 1 <= size <= 100:
            raise DataValidationError()
        async with self._factory() as work:
            await authorize(work.types, actor, manage=False)
            return await work.types.page(page, size)

    async def get(self, actor: DataActor, identifier: UUID) -> DataType:
        async with self._factory() as work:
            await authorize(work.types, actor, manage=False)
            value = await work.types.get(identifier)
            if value is None:
                raise IdentityNotFound()
            return value

    async def preflight(self, actor: DataActor) -> None:
        async with self._factory() as work:
            await authorize(work.types, actor, manage=True)

    async def create(
        self, actor: DataActor, code: str, name: str, policy: DataPolicy, request_id: str
    ) -> DataType:
        validate_type_labels(code, name)
        now = datetime.now(UTC)
        value = DataType(uuid4(), code, name, "draft", 1, policy, actor.user_id, now, now)
        async with self._factory() as work:
            await authorize(work.types, actor, manage=True)
            if not await work.types.create(value):
                raise DataPolicyChanged()
            await work.types.audit(actor, value, "data.type.create", request_id)
            await work.commit()
        return value

    async def edit(
        self, actor: DataActor, identifier: UUID, expected: int, policy: DataPolicy, request_id: str
    ) -> DataType:
        async with self._factory() as work:
            await authorize(work.types, actor, manage=True)
            current = await work.types.get(identifier, exclusive=True)
            if current is None:
                raise IdentityNotFound()
            await authorize(work.types, actor, manage=True)
            if current.status != "draft" or current.revision != expected:
                raise DataPolicyChanged()
            value = replace(
                current, policy=policy, revision=expected + 1, updated_at=datetime.now(UTC)
            )
            if not await work.types.update(value, expected):
                raise DataPolicyChanged()
            await work.types.audit(actor, value, "data.type.update", request_id)
            await work.commit()
        return value

    async def status(
        self,
        actor: DataActor,
        identifier: UUID,
        expected: int,
        target: Literal["active", "paused"],
        request_id: str,
    ) -> DataType:
        async with self._factory() as work:
            await authorize(work.types, actor, manage=True)
            current = await work.types.get(identifier, exclusive=True)
            if current is None:
                raise IdentityNotFound()
            await authorize(work.types, actor, manage=True)
            if (
                current.revision != expected
                or target
                not in {"draft": {"active"}, "active": {"paused"}, "paused": {"active"}}[
                    current.status
                ]
            ):
                raise DataPolicyChanged()
            state = TypeLifecycle(current.status, current.revision).transition(target, expected)
            now = datetime.now(UTC)
            value = replace(
                current,
                status=state.status,
                revision=state.revision,
                updated_at=now,
                frozen_at=current.frozen_at or now,
                dedup_key_id=current.dedup_key_id or self._active_dedup_key_id,
            )
            if not await work.types.update(value, expected):
                raise DataPolicyChanged()
            await work.types.audit(
                actor,
                value,
                "data.type.activate" if target == "active" else "data.type.pause",
                request_id,
            )
            await work.commit()
        return value
