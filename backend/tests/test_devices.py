"""Device transport and lifecycle boundaries without external services."""

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_auth_http import http_case as http_case

from api_platform.application.devices import (
    Device,
    DeviceConflict,
    authorize,
    change_device,
    create_device,
    validate_code,
    validate_name,
)
from api_platform.application.identity_sessions import SessionState, SessionUser
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    IdentityReauthenticationRequired,
    TokenSession,
    TokenUser,
)
from api_platform.application.identity_users import FixedRole, InvalidUserRequest
from api_platform.presentation.devices import router


@pytest.mark.parametrize("value", ["", "ab", "Abc", "abc\n", "a b", "éaa", "a" * 65])
def test_invalid_code_is_not_normalized(value):
    with pytest.raises(InvalidUserRequest):
        validate_code(value)


@pytest.mark.parametrize("value", ["", "  ", "\x00", "\ud800", "a" * 101])
def test_invalid_name_is_rejected(value):
    with pytest.raises(InvalidUserRequest):
        validate_name(value)


def scenario():
    now = datetime.now(UTC)
    owner_id, target, session_id = uuid4(), uuid4(), uuid4()
    owner = TokenUser(
        SessionUser(owner_id, "human", "active", 1, False, None),
        "super_admin",
        frozenset({"device.read", "device.manage"}),
        frozenset(),
    )
    subject = TokenUser(
        SessionUser(target, "machine", "active", 1, False, None),
        "api_user",
        frozenset(),
        frozenset(),
        True,
    )
    session = TokenSession(
        SessionState(
            session_id, owner_id, 1, b"x", now + timedelta(hours=1), now + timedelta(hours=2), None
        ),
        now,
    )
    users = SimpleNamespace(
        user=AsyncMock(side_effect=lambda key, **_: owner if key == owner_id else subject),
        session=AsyncMock(return_value=session),
        role=AsyncMock(return_value=FixedRole(uuid4(), "api_user", "machine")),
        create=AsyncMock(),
        audit=AsyncMock(),
        change=AsyncMock(),
        lock_sessions=AsyncMock(),
    )
    device = Device(target, "fixture_device", "原名称", "active", 1, owner_id, now, now)
    work = SimpleNamespace(
        users=users,
        devices=SimpleNamespace(
            get=AsyncMock(return_value=device), create=AsyncMock(), change=AsyncMock()
        ),
        commit=AsyncMock(),
    )

    @asynccontextmanager
    async def factory():
        yield work

    return factory, work, ActorReference(owner_id, session_id), device, owner, session


@pytest.mark.parametrize("role", ["admin", "user"])
async def test_role_check_even_with_permission(role):
    _, work, actor, _, owner, _ = scenario()
    work.users.user.side_effect = None
    work.users.user.return_value = replace(owner, role=role)
    with pytest.raises(IdentityForbidden):
        await authorize(work, actor, write=False)


async def test_write_requires_recent_same_session_proof():
    _, work, actor, _, _, session = scenario()
    work.users.session.return_value = replace(
        session, reauthenticated_at=datetime.now(UTC) - timedelta(minutes=6)
    )
    await authorize(work, actor, write=False)
    with pytest.raises(IdentityReauthenticationRequired):
        await authorize(work, actor, write=True)


async def test_creation_audit_failure_never_commits():
    factory, work, actor, _, _, _ = scenario()
    work.users.audit.side_effect = RuntimeError("synthetic audit unavailable")
    with pytest.raises(RuntimeError):
        await create_device(factory, actor, "fixture_device", "设备")
    work.commit.assert_not_awaited()
    metadata, _, password, expiry = work.users.create.await_args.args
    assert metadata.username == "device_" + metadata.id.hex
    assert metadata.id.version == 4 and metadata.principal_type == "machine"
    assert metadata.device_managed and password is None and expiry is None


async def test_stale_revision_precedes_noop_and_maximum_rejects_change():
    factory, work, actor, current, _, _ = scenario()
    with pytest.raises(DeviceConflict) as error:
        await change_device(factory, actor, current.id, 2, current.name, status=False)
    assert error.value.code == "DEVICE_REVISION_CONFLICT"
    assert await change_device(factory, actor, current.id, 1, current.name, status=False) == current
    work.devices.change.assert_not_awaited()
    work.users.audit.assert_not_awaited()
    maximum = replace(current, revision=2147483647)
    work.devices.get.return_value = maximum
    assert (
        await change_device(
            factory, actor, current.id, maximum.revision, current.name, status=False
        )
        == maximum
    )
    with pytest.raises(DeviceConflict) as error:
        await change_device(factory, actor, current.id, maximum.revision, "新名称", status=False)
    assert error.value.code == "DEVICE_REVISION_EXHAUSTED"


@pytest.mark.parametrize(
    "payload",
    [
        '{"code":"fixture_device","code":"other_code","name":"name"}',
        '{"code":"fixture_device","name":"name","subject_id":"untrusted"}',
        '{"code":"fixture_device","name":null}',
    ],
)
async def test_http_ambiguous_creation_never_calls_usecase(http_case, payload):
    client, _ = http_case
    client._transport.app.include_router(router)
    service = SimpleNamespace(actor=AsyncMock(), preflight=AsyncMock(), create=AsyncMock())
    client._transport.app.state.devices = service
    response = await client.post(
        "/api/v1/devices",
        content=payload,
        headers={"Authorization": "Bearer synthetic", "Content-Type": "application/json"},
    )
    assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
    service.create.assert_not_awaited()


async def test_http_limit_query_uuid_and_conflict_contract(http_case):
    client, _ = http_case
    app = client._transport.app
    app.include_router(router)
    _, _, _, value, _, _ = scenario()
    service = SimpleNamespace(
        actor=AsyncMock(),
        preflight=AsyncMock(),
        create=AsyncMock(return_value=value),
        get=AsyncMock(return_value=value),
        change=AsyncMock(side_effect=DeviceConflict("DEVICE_REVISION_CONFLICT")),
        page=AsyncMock(return_value=([value], 1)),
    )
    app.state.devices = service
    headers = {"Authorization": "Bearer synthetic", "Content-Type": "application/json"}
    response = await client.post("/api/v1/devices", content=b" " * 16385, headers=headers)
    assert response.status_code == 413
    for path in [
        "/api/v1/devices?code=a&code=b",
        "/api/v1/devices?unknown=1",
        "/api/v1/devices/00000000-0000-1000-8000-000000000001",
        f"/api/v1/devices/{value.id}?extra=1",
    ]:
        assert (await client.get(path, headers=headers)).status_code == 422
    response = await client.put(
        f"/api/v1/devices/{value.id}", json={"name": "new", "expected_revision": 1}, headers=headers
    )
    assert (
        response.status_code == 409
        and response.json()["data"]["error_code"] == "DEVICE_REVISION_CONFLICT"
    )
    assert response.headers["cache-control"] == "no-store" and response.headers["x-request-id"]
    assert (await client.get("/api/v1/devices")).status_code == 401


@pytest.mark.parametrize(
    "change",
    [
        {"schema": "public"},
        {"operation": "delete"},
        {"phase": "invalid"},
        {"extra": 1},
        {"actor": "invalid"},
    ],
)
def test_device_process_worker_rejects_unscoped_context(change):
    from _device_process_worker import validate_context

    value = dict(
        schema="test_identity_" + uuid4().hex,
        actor=str(uuid4()),
        session=str(uuid4()),
        target=str(uuid4()),
        operation="create",
        phase="before_commit",
    )
    assert validate_context(value) == value
    with pytest.raises(ValueError):
        validate_context(value | change)
