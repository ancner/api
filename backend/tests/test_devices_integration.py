"""Device lifecycle, races and atomic recovery on disposable PostgreSQL schemas."""

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import SQLAlchemyError
from test_auth_http_integration import real_http as real_http
from test_identity_http_integration import login_headers
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case
from test_users_integration import reauthenticate, set_role

from api_platform.bootstrap.app import create_app
from api_platform.infrastructure.identity_schema import (
    api_tokens,
    auth_sessions,
    devices,
    permissions,
    role_permissions,
    roles,
    security_audit_events,
    users,
)
from api_platform.infrastructure.identity_users import SqlUserRepository

pytestmark = pytest.mark.integration
BASE = "/api/v1/devices"


@pytest.fixture
def settings(settings):
    return settings.model_copy(update={"devices_enabled": True})


async def ready(real_http):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    await reauthenticate(client, headers, case)
    return client, headers, case, app


async def create(client, headers, code="fixture_device"):
    return await client.post(BASE, headers=headers, json={"code": code, "name": "设备 名称"})


async def test_device_complete_lifecycle_token_revocation_and_exact_metadata(
    real_http, identity_engine
):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    assert (await create(client, headers)).status_code == 403
    await reauthenticate(client, headers, case)
    created = await create(client, headers)
    assert created.status_code == 201 and created.headers["cache-control"] == "no-store"
    data = created.json()["data"]
    key, path = UUID(data["id"]), BASE + "/" + data["id"]
    assert data["id"] == data["subject_id"] and data["revision"] == 1
    assert set(data) == {
        "id",
        "subject_id",
        "code",
        "name",
        "status",
        "revision",
        "created_by",
        "created_at",
        "updated_at",
    }
    profile = (await client.get("/api/v1/me", headers=headers)).json()["data"]
    assert profile["ranges"]["device.manage"] == ["all"]
    assert (await client.get(BASE + "?code=fixture_device&status=active", headers=headers)).json()[
        "data"
    ]["total"] == 1
    assert (await client.get(BASE + "?code=other_device", headers=headers)).json()["data"][
        "total"
    ] == 0
    token_path = f"/api/v1/users/{key}/tokens"
    issued = await client.post(
        token_path, headers=headers, json={"name": "device", "scopes": ["profile.read"]}
    )
    assert issued.status_code == 201
    machine = {"Authorization": "Bearer " + issued.json()["data"]["token"]}
    assert (await client.get("/api/v1/me", headers=machine)).status_code == 200
    assert (await client.get(BASE, headers=machine)).status_code == 403
    same = await client.put(
        path, headers=headers, json={"name": data["name"], "expected_revision": 1}
    )
    assert same.json()["data"] == data
    renamed = await client.put(
        path, headers=headers, json={"name": "新名称", "expected_revision": 1}
    )
    assert renamed.status_code == 200 and renamed.json()["data"]["revision"] == 2
    stale = await client.put(path, headers=headers, json={"name": "新名称", "expected_revision": 1})
    assert (
        stale.status_code == 409
        and stale.json()["data"]["error_code"] == "DEVICE_REVISION_CONFLICT"
    )
    for target, revision in [("disabled", 2), ("active", 3)]:
        response = await client.put(
            path + "/status",
            headers=headers,
            json={"status": target, "expected_revision": revision},
        )
        assert response.status_code == 200 and response.json()["data"]["revision"] == revision + 1
        assert (await client.get("/api/v1/me", headers=machine)).status_code == 401
    assert (
        await client.post(
            token_path, headers=headers, json={"name": "replacement", "scopes": ["profile.read"]}
        )
    ).status_code == 201
    assert (
        await client.put(
            f"/api/v1/users/{key}/status", headers=headers, json={"status": "disabled"}
        )
    ).status_code == 409
    async with identity_engine.connect() as conn:
        row = (await conn.execute(sa.select(users).where(users.c.id == key))).mappings().one()
        assert row["username"] == "device_" + key.hex and row["password_hash"] is None
        assert row["status"] == "active" and row["auth_epoch"] == 3
        events = (
            (
                await conn.execute(
                    sa.select(security_audit_events.c.action).where(
                        security_audit_events.c.target_id == key
                    )
                )
            )
            .scalars()
            .all()
        )
        assert (
            events.count("device.create") == 1
            and events.count("device.name.update") == 1
            and events.count("device.status.update") == 2
        )


async def test_device_concurrent_code_and_revision_changes_preserve_single_facts(
    real_http, identity_engine
):
    client, headers, _, _ = await ready(real_http)
    responses = await asyncio.gather(*(create(client, headers) for _ in range(4)))
    assert sorted(r.status_code for r in responses) == [201, 409, 409, 409]
    data = next(r.json()["data"] for r in responses if r.status_code == 201)
    path = BASE + "/" + data["id"]
    responses = await asyncio.gather(
        client.put(path, headers=headers, json={"name": "changed", "expected_revision": 1}),
        client.put(
            path + "/status", headers=headers, json={"status": "disabled", "expected_revision": 1}
        ),
    )
    assert sorted(r.status_code for r in responses) == [200, 409]
    current = (await client.get(path, headers=headers)).json()["data"]
    assert current["revision"] == 2
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(devices)) == 1
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(users)
                .where(users.c.username.like("device_%"))
            )
            == 1
        )
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action.like("device.%"))
            )
            == 2
        )


async def test_device_audit_failure_rolls_back_creation_name_status_and_revocation(
    real_http, identity_engine
):
    client, headers, _, _ = await ready(real_http)
    with patch.object(SqlUserRepository, "audit", AsyncMock(side_effect=SQLAlchemyError)):
        assert (await create(client, headers)).status_code == 503
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(devices)) == 0
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(users)
                .where(users.c.username.like("device_%"))
            )
            == 0
        )
    data = (await create(client, headers)).json()["data"]
    path = BASE + "/" + data["id"]
    issued = await client.post(
        f"/api/v1/users/{data['id']}/tokens",
        headers=headers,
        json={"name": "retained", "scopes": ["profile.read"]},
    )
    assert issued.status_code == 201
    machine = {"Authorization": "Bearer " + issued.json()["data"]["token"]}
    for suffix, body in [
        ("", {"name": "should_rollback", "expected_revision": 1}),
        ("/status", {"status": "disabled", "expected_revision": 1}),
    ]:
        with patch.object(SqlUserRepository, "audit", AsyncMock(side_effect=SQLAlchemyError)):
            assert (await client.put(path + suffix, headers=headers, json=body)).status_code == 503
        assert (await client.get(path, headers=headers)).json()["data"] == data
        assert (await client.get("/api/v1/me", headers=machine)).status_code == 200


@pytest.mark.parametrize("role", ["admin", "user", "api_user"])
async def test_device_management_rejects_other_roles(real_http, identity_engine, role):
    client, headers, case, _ = await ready(real_http)
    async with identity_engine.begin() as conn:
        if role == "api_user":
            # A converted machine cannot keep using its old human access session.
            grant = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "api_user"))
            await conn.execute(
                users.update()
                .where(users.c.id == case["user"])
                .values(
                    role_id=grant,
                    principal_type="machine",
                    password_hash=None,
                    password_expires_at=None,
                    must_change_password=False,
                )
            )
        else:
            await set_role(conn, case, role)
    for method, path, body in [
        ("GET", BASE, None),
        ("POST", BASE, {"code": "fixture_device", "name": "name"}),
    ]:
        response = await client.request(method, path, headers=headers, json=body)
        assert response.status_code in {401, 403}
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(devices)) == 0


async def test_device_permissions_reauthentication_and_strict_inputs(real_http, identity_engine):
    client, headers, case, app = await ready(real_http)
    for body in [
        {"code": "Upper", "name": "name"},
        {"code": "valid_code", "name": "\x00"},
        {"code": "valid_code", "name": "name", "subject_id": str(uuid4())},
    ]:
        assert (await client.post(BASE, headers=headers, json=body)).status_code == 422
    assert (
        await client.post(
            BASE,
            headers={**headers, "Content-Type": "application/json"},
            content=b'{"code":"valid_code","name":"\\ud800"}',
        )
    ).status_code == 422
    for query in [
        "?page=0",
        "?page_size=101",
        "?status=unknown",
        "?code=ABC",
        "?page=1&page=2",
        "?unknown=1",
    ]:
        assert (await client.get(BASE + query, headers=headers)).status_code == 422
    data = (await create(client, headers)).json()["data"]
    key = UUID(data["id"])
    async with identity_engine.begin() as conn:
        await conn.execute(devices.update().where(devices.c.id == key).values(revision=2147483647))
    same = await client.put(
        BASE + "/" + str(key),
        headers=headers,
        json={"name": data["name"], "expected_revision": 2147483647},
    )
    assert same.status_code == 200
    full = await client.put(
        BASE + "/" + str(key),
        headers=headers,
        json={"name": "new", "expected_revision": 2147483647},
    )
    assert (
        full.status_code == 409 and full.json()["data"]["error_code"] == "DEVICE_REVISION_EXHAUSTED"
    )
    async with identity_engine.begin() as conn:
        grant = await conn.scalar(
            sa.select(permissions.c.id).where(permissions.c.code == "device.manage")
        )
        role_id = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "super_admin"))
        await conn.execute(
            role_permissions.delete().where(
                role_permissions.c.role_id == role_id, role_permissions.c.permission_id == grant
            )
        )
    assert (await client.get(BASE, headers=headers)).status_code == 200
    assert (await create(client, headers, "other_device")).status_code == 403


async def test_device_token_issue_and_disable_race_leaves_no_active_credential(
    real_http, identity_engine
):
    client, headers, _, _ = await ready(real_http)
    data = (await create(client, headers)).json()["data"]
    key = UUID(data["id"])
    issued, disabled = await asyncio.gather(
        client.post(
            f"/api/v1/users/{key}/tokens",
            headers=headers,
            json={"name": "race", "scopes": ["profile.read"]},
        ),
        client.put(
            f"{BASE}/{key}/status",
            headers=headers,
            json={"status": "disabled", "expected_revision": 1},
        ),
    )
    assert disabled.status_code == 200 and issued.status_code in {201, 403}
    if issued.status_code == 201:
        assert (
            await client.get(
                "/api/v1/me", headers={"Authorization": "Bearer " + issued.json()["data"]["token"]}
            )
        ).status_code == 401
    async with identity_engine.connect() as conn:
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(api_tokens)
                .where(api_tokens.c.user_id == key, api_tokens.c.revoked_at.is_(None))
            )
            == 0
        )


@pytest.mark.parametrize("phase", ["before_commit", "after_commit"])
@pytest.mark.parametrize("operation", ["create", "disable"])
async def test_device_process_exit_unknown_result_is_only_reconciled_by_reads(
    real_http, identity_engine, phase, operation
):
    client, headers, case, app = await ready(real_http)
    data = (await create(client, headers)).json()["data"] if operation == "disable" else None
    identity = app.state.authentication._identity.access_tokens.verify(headers["Authorization"][7:])
    async with identity_engine.connect() as conn:
        schema = await conn.scalar(sa.text("SELECT current_schema()"))
    context = dict(
        schema=schema,
        actor=str(case["user"]),
        session=str(identity.session_id),
        target=data["id"] if data else str(uuid4()),
        operation=operation,
        phase=phase,
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(Path(__file__).with_name("_device_process_worker.py")),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        output, errors = await asyncio.wait_for(
            process.communicate(json.dumps(context).encode()), 20
        )
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    assert process.returncode == 73 and not errors
    assert output.strip() == ("Device crash phase: " + phase).encode()
    records = (
        await client.get(
            BASE + "?code=" + ("fixture_device" if data else "process_device"), headers=headers
        )
    ).json()["data"]["items"]
    committed = phase == "after_commit"
    if operation == "create":
        assert len(records) == int(committed)
    else:
        assert len(records) == 1 and records[0]["status"] == ("disabled" if committed else "active")
        assert records[0]["revision"] == (2 if committed else 1)
    async with identity_engine.connect() as conn:
        assert await conn.scalar(
            sa.select(sa.func.count()).select_from(users).where(users.c.username.like("device_%"))
        ) == len(records)
        assert await conn.scalar(
            sa.select(sa.func.count())
            .select_from(security_audit_events)
            .where(security_audit_events.c.action.like("device.%"))
        ) == (1 + int(committed) if data else int(committed))


async def test_device_reauthentication_rechecked_and_management_switch_does_not_stop_identity(
    real_http, identity_engine, settings
):
    client, headers, case, app = await ready(real_http)
    data = (await create(client, headers)).json()["data"]
    path = BASE + "/" + data["id"]
    issued = await client.post(
        f"/api/v1/users/{data['id']}/tokens",
        headers=headers,
        json={"name": "retained", "scopes": ["profile.read"]},
    )
    assert issued.status_code == 201
    machine = {"Authorization": "Bearer " + issued.json()["data"]["token"]}
    identity = app.state.authentication._identity.access_tokens.verify(headers["Authorization"][7:])
    async with identity_engine.begin() as conn:
        await conn.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == identity.session_id)
            .values(reauthenticated_at=datetime.now(UTC) - timedelta(minutes=6))
        )
    expired = await client.put(
        path, headers=headers, json={"name": "blocked", "expected_revision": 1}
    )
    assert (
        expired.status_code == 403
        and expired.json()["data"]["error_code"] == "AUTH_REAUTH_REQUIRED"
    )
    assert (await client.get(path, headers=headers)).json()["data"] == data
    resources = app.state.resources

    @asynccontextmanager
    async def reuse(_):
        yield resources

    closed = create_app(
        settings.model_copy(update={"devices_enabled": False}), resource_factory=reuse
    )
    async with closed.router.lifespan_context(closed):
        async with AsyncClient(
            transport=ASGITransport(closed), base_url="https://platform.example.test"
        ) as other:
            assert (await other.get(BASE, headers=headers)).status_code == 404
            assert (await other.get("/api/v1/me", headers=machine)).status_code == 200
            assert (
                "device.manage"
                not in (await other.get("/api/v1/me", headers=headers)).json()["data"]["actions"]
            )
            rejected = await other.put(
                f"/api/v1/users/{data['id']}/status", headers=headers, json={"status": "disabled"}
            )
            assert rejected.status_code == 409
            assert rejected.json()["data"]["error_code"] == "DEVICE_PRINCIPAL_MANAGED"
