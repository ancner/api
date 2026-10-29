"""Only disposable PostgreSQL schemas; no device creation API exists in the foundation batch."""

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from identity_support import migrate
from sqlalchemy.exc import IntegrityError
from test_auth_http_integration import real_http as real_http
from test_identity_http_integration import login_headers
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case
from test_users_integration import create, reauthenticate, set_role

from api_platform.infrastructure.identity_schema import (
    devices,
    permissions,
    role_permissions,
    roles,
    users,
)

pytestmark = pytest.mark.integration


async def bind(engine, subject, creator, code="fixture_device"):
    now = datetime.now(UTC)
    async with engine.begin() as conn:
        await conn.execute(
            devices.insert().values(
                id=subject,
                code=code,
                revision=1,
                created_by=creator,
                created_at=now,
                updated_at=now,
            )
        )


async def test_old_management_cannot_bypass_binding_and_device_switch_stays_off(
    real_http, identity_engine
):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    await reauthenticate(client, headers, case)
    created = await create(client, headers, "api_user")
    assert created.status_code == 201 and created.json()["data"]["device_managed"] is False
    subject = UUID(created.json()["data"]["id"])
    await bind(identity_engine, subject, case["user"])
    path = f"/api/v1/users/{subject}"
    assert (await client.get(path, headers=headers)).json()["data"]["device_managed"] is True
    for method, suffix, body in [
        ("PUT", "status", {"status": "disabled"}),
        ("PUT", "role", {"role_code": "user"}),
        ("POST", "password-reset", {}),
    ]:
        rejected = await client.request(method, path + "/" + suffix, headers=headers, json=body)
        assert rejected.status_code == 409
        assert rejected.json()["data"]["error_code"] == "DEVICE_PRINCIPAL_MANAGED"
        assert rejected.headers["cache-control"] == "no-store"
    token_path = path + "/tokens"
    token_body = {"name": "Device fixture", "scopes": ["profile.read"]}
    issued = await client.post(token_path, headers=headers, json=token_body)
    assert issued.status_code == 201
    token_id = issued.json()["data"]["id"]
    async with identity_engine.begin() as conn:
        await set_role(conn, case, "admin")
    assert (await client.get(path, headers=headers)).status_code == 200
    assert (await client.get(token_path, headers=headers)).status_code == 200
    assert (await client.post(token_path, headers=headers, json=token_body)).status_code == 403
    assert (await client.delete(token_path + "/" + token_id, headers=headers)).status_code == 403
    async with identity_engine.begin() as conn:
        await set_role(conn, case, "super_admin")
    assert (await client.delete(token_path + "/" + token_id, headers=headers)).status_code == 200
    async with identity_engine.begin() as conn:
        permission = await conn.scalar(
            sa.select(permissions.c.id).where(permissions.c.code == "device.manage")
        )
        role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "super_admin"))
        await conn.execute(
            role_permissions.delete().where(
                role_permissions.c.role_id == role, role_permissions.c.permission_id == permission
            )
        )
    assert (await client.post(token_path, headers=headers, json=token_body)).status_code == 403
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(users.c.status).where(users.c.id == subject)) == "active"
        assert (
            await conn.scalar(sa.select(users.c.principal_type).where(users.c.id == subject))
            == "machine"
        )
        assert await conn.scalar(sa.select(devices.c.revision).where(devices.c.id == subject)) == 1
    assert (await client.get("/api/v1/devices", headers=headers)).status_code == 404


async def test_device_permission_seeds_and_unused_downgrade_round_trip(identity_engine):
    async with identity_engine.begin() as conn:
        grants = (
            await conn.execute(
                sa.select(roles.c.code, permissions.c.code, permissions.c.machine_allowed)
                .select_from(roles.join(role_permissions).join(permissions))
                .where(permissions.c.code.in_(["device.read", "device.manage"]))
            )
        ).all()
        assert set(grants) == {
            ("super_admin", "device.read", False),
            ("super_admin", "device.manage", False),
        }
        await conn.run_sync(lambda sync: migrate(sync, "0003_claim_foundation", downgrade=True))
        assert await conn.scalar(sa.select(sa.func.count()).select_from(permissions)) == 22
        await conn.run_sync(lambda sync: migrate(sync, "head"))
        assert await conn.scalar(sa.select(sa.func.count()).select_from(permissions)) == 32


@pytest.mark.parametrize(
    "change",
    [
        {"code": "Upper"},
        {"code": "ab"},
        {"code": "abc\n"},
        {"revision": 0},
        {"id": uuid4()},
        {"created_by": uuid4()},
    ],
)
async def test_device_constraints_and_used_downgrade_preserve_binding(identity_engine, change):
    from test_identity_migrations import add_user

    creator = await add_user(identity_engine)
    async with identity_engine.connect() as conn:
        role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "api_user"))
    subject = await add_user(
        identity_engine, principal_type="machine", role_id=role, password_hash=None
    )
    now = datetime.now(UTC)
    row = dict(
        id=subject["id"],
        code="fixture_device",
        revision=1,
        created_by=creator["id"],
        created_at=now,
        updated_at=now,
    )
    with pytest.raises(IntegrityError):
        async with identity_engine.begin() as conn:
            await conn.execute(devices.insert().values(**(row | change)))
    await bind(identity_engine, subject["id"], creator["id"])
    with pytest.raises(RuntimeError, match="unused feature"):
        async with identity_engine.begin() as conn:
            await conn.run_sync(lambda sync: migrate(sync, "0003_claim_foundation", downgrade=True))
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(devices)) == 1


async def test_binding_unique_subject_unique_code_and_restricted_user_delete(identity_engine):
    from test_identity_migrations import add_user

    creator = await add_user(identity_engine)
    async with identity_engine.connect() as conn:
        role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "api_user"))
    first = await add_user(
        identity_engine, principal_type="machine", role_id=role, password_hash=None
    )
    second = await add_user(
        identity_engine, principal_type="machine", role_id=role, password_hash=None
    )
    await bind(identity_engine, first["id"], creator["id"])
    for subject, code in [(first["id"], "other_device"), (second["id"], "fixture_device")]:
        with pytest.raises(IntegrityError):
            await bind(identity_engine, subject, creator["id"], code)
    with pytest.raises(IntegrityError):
        async with identity_engine.begin() as conn:
            await conn.execute(users.delete().where(users.c.id == first["id"]))
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(devices)) == 1


async def test_downgrade_waits_for_inflight_binding_and_preserves_committed_identity(
    identity_engine,
):
    from test_identity_migrations import add_user

    creator = await add_user(identity_engine)
    async with identity_engine.connect() as conn:
        role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "api_user"))
    subject = await add_user(
        identity_engine, principal_type="machine", role_id=role, password_hash=None
    )
    # Undo the newer, unrelated revisions first so the observed downgrade starts at the
    # device revisions this test is about, not behind other migrations' own lock waits.
    async with identity_engine.begin() as conn:
        await conn.run_sync(lambda sync: migrate(sync, "0006_device_tasks", downgrade=True))
    reached_ddl = asyncio.Event()

    def observe(conn, cursor, statement, parameters, context, executemany):
        # Accept either lock or DROP so the test also detects the unsafe check-then-DROP order.
        if "devices" in statement and statement.lstrip().startswith(("LOCK TABLE", "DROP TABLE")):
            reached_ddl.set()

    async def downgrade():
        async with identity_engine.begin() as conn:
            await conn.run_sync(lambda sync: migrate(sync, "0003_claim_foundation", downgrade=True))

    sa.event.listen(identity_engine.sync_engine, "before_cursor_execute", observe)
    task = None
    try:
        async with identity_engine.connect() as writer:
            await writer.begin()
            now = datetime.now(UTC)
            await writer.execute(
                devices.insert().values(
                    id=subject["id"],
                    code="inflight_device",
                    revision=1,
                    created_by=creator["id"],
                    created_at=now,
                    updated_at=now,
                )
            )
            task = asyncio.create_task(downgrade())
            await asyncio.wait_for(reached_ddl.wait(), 10)
            await writer.commit()
            with pytest.raises(RuntimeError, match="unused feature"):
                await task
        async with identity_engine.connect() as conn:
            assert await conn.scalar(sa.select(devices.c.id)) == subject["id"]
            assert (
                await conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
                == "0006_device_tasks"
            )
            assert await conn.scalar(sa.select(sa.func.count()).select_from(permissions)) == 32
    finally:
        if task is not None:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        sa.event.remove(identity_engine.sync_engine, "before_cursor_execute", observe)


@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
async def test_downgrade_rejects_retained_snapshots_without_changing_schema(
    identity_engine, isolation
):
    async with identity_engine.connect() as conn:
        await conn.execution_options(isolation_level=isolation)
        with pytest.raises(RuntimeError, match="requires READ COMMITTED"):
            async with conn.begin():
                await conn.run_sync(
                    lambda sync: migrate(sync, "0003_claim_foundation", downgrade=True)
                )
    async with identity_engine.connect() as conn:
        assert (
            await conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
            == "0014_open_field_limits"
        )
        assert await conn.scalar(sa.select(sa.func.count()).select_from(devices)) == 0
        assert await conn.scalar(sa.select(sa.func.count()).select_from(permissions)) == 32
