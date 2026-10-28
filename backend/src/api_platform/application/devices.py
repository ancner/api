"""Device lifecycle with immutable dedicated identities and atomic audit."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from api_platform.application.identity_sessions import AuthenticationLimiterUnavailable
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    IdentityNotFound,
    IdentityReauthenticationRequired,
    _actor,
)
from api_platform.application.identity_users import (
    IdentityConflict,
    InvalidUserRequest,
    UserMetadata,
    UserRepository,
)
from api_platform.application.reauthentication_policy import reauthentication_required
from api_platform.application.transactions import UnitOfWork

MAX_REVISION = 2147483647


class DeviceConflict(IdentityConflict):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__()


@dataclass(frozen=True)
class Device:
    id: UUID
    code: str
    name: str
    status: str
    revision: int
    created_by: UUID
    created_at: datetime
    updated_at: datetime


def validate_code(value: str) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[a-z][a-z0-9_]{2,63}", value, re.ASCII) is None:
        raise InvalidUserRequest()


def validate_name(value: str) -> None:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 100
        or not value.strip()
        or "\x00" in value
        or any(0xD800 <= ord(char) <= 0xDFFF for char in value)
    ):
        raise InvalidUserRequest()


class DeviceRepository(Protocol):
    async def get(self, target: UUID, *, lock: bool = False) -> Device | None: ...
    async def page(
        self, page: int, size: int, code: str | None, status: str | None
    ) -> tuple[list[Device], int]: ...
    async def create(self, device: Device) -> None: ...
    async def change(self, device: Device, value: str, *, status: bool, now: datetime) -> None: ...


class DeviceWork(UnitOfWork, Protocol):
    @property
    def users(self) -> UserRepository: ...
    @property
    def devices(self) -> DeviceRepository: ...


async def authorize(
    work: DeviceWork, actor: ActorReference, *, write: bool, target: UUID | None = None
) -> None:
    parties = {
        key: await work.users.user(key, lock=True)
        for key in sorted({actor.user_id} | ({target} if target else set()))
    }
    session = await work.users.session(actor.session_id, lock=True)
    now = datetime.now(UTC)
    owner = _actor(
        parties[actor.user_id], session, "device.manage" if write else "device.read", now
    )
    if owner.role != "super_admin" or owner.state.principal_type != "human":
        raise IdentityForbidden()
    assert session is not None
    if (
        write
        and reauthentication_required()
        and (
            session.reauthenticated_at is None
            or not now - timedelta(minutes=5) <= session.reauthenticated_at <= now
        )
    ):
        raise IdentityReauthenticationRequired()
    if target is not None:
        subject = parties[target]
        if subject is None or not subject.device_managed:
            raise IdentityNotFound()
        if subject.role != "api_user" or subject.state.principal_type != "machine":
            raise AuthenticationLimiterUnavailable()


async def preflight(
    factory: Callable[[], DeviceWork], actor: ActorReference, *, write: bool
) -> None:
    async with factory() as work:
        await authorize(work, actor, write=write)


async def catalogue(
    factory: Callable[[], DeviceWork],
    actor: ActorReference,
    page: int,
    size: int,
    code: str | None,
    status: str | None,
) -> tuple[list[Device], int]:
    if (
        type(page) is not int
        or page < 1
        or type(size) is not int
        or not 1 <= size <= 100
        or status not in {None, "active", "disabled"}
    ):
        raise InvalidUserRequest()
    if code is not None:
        validate_code(code)
    async with factory() as work:
        await authorize(work, actor, write=False)
        return await work.devices.page(page, size, code, status)


async def detail(factory: Callable[[], DeviceWork], actor: ActorReference, target: UUID) -> Device:
    async with factory() as work:
        await authorize(work, actor, write=False, target=target)
        result = await work.devices.get(target)
        if result is None:
            raise IdentityNotFound()
        return result


async def create_device(
    factory: Callable[[], DeviceWork],
    actor: ActorReference,
    code: str,
    name: str,
    request_id: str | None = None,
) -> Device:
    validate_code(code)
    validate_name(name)
    async with factory() as work:
        await authorize(work, actor, write=True)
        role = await work.users.role("api_user")
        if role is None or role.principal_type != "machine":
            raise AuthenticationLimiterUnavailable()
        now, key = datetime.now(UTC), uuid4()
        result = Device(key, code, name, "active", 1, actor.user_id, now, now)
        await work.users.create(
            UserMetadata(
                key,
                "device_" + key.hex,
                name,
                "machine",
                "api_user",
                "active",
                False,
                now,
                now,
                True,
            ),
            role,
            None,
            None,
        )
        await work.devices.create(result)
        await work.users.audit(actor.user_id, key, "device.create", now, request_id)
        await work.commit()
        return result


async def change_device(
    factory: Callable[[], DeviceWork],
    actor: ActorReference,
    target: UUID,
    expected: int,
    value: str,
    *,
    status: bool,
    request_id: str | None = None,
) -> Device:
    if type(expected) is not int or not 1 <= expected <= MAX_REVISION:
        raise InvalidUserRequest()
    if status:
        if value not in {"active", "disabled"}:
            raise InvalidUserRequest()
    else:
        validate_name(value)
    async with factory() as work:
        await authorize(work, actor, write=True, target=target)
        current = await work.devices.get(target, lock=True)
        if current is None:
            raise IdentityNotFound()
        if current.revision != expected:
            raise DeviceConflict("DEVICE_REVISION_CONFLICT")
        if value == (current.status if status else current.name):
            return current
        if current.revision == MAX_REVISION:
            raise DeviceConflict("DEVICE_REVISION_EXHAUSTED")
        now = datetime.now(UTC)
        if status:
            await work.users.lock_sessions([target])
            await work.users.change(
                target, "user.status.update", value, None, None, now, True, True
            )
        await work.devices.change(current, value, status=status, now=now)
        await work.users.audit(
            actor.user_id,
            target,
            "device.status.update" if status else "device.name.update",
            now,
            request_id,
        )
        result = await work.devices.get(target)
        assert result is not None
        await work.commit()
        return result
