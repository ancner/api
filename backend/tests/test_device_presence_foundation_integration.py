"""Presence foundation only on isolated PostgreSQL 17 schemas."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from identity_support import migrate
from sqlalchemy.exc import IntegrityError
from test_device_foundation_integration import bind
from test_identity_migrations import add_user
from test_session_integration import session_case as session_case

from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    authenticate_token,
    issue_token,
)
from api_platform.infrastructure.identity_schema import (
    api_token_permissions,
    api_tokens,
    auth_sessions,
    device_presence,
    devices,
    permissions,
    role_permissions,
    roles,
    security_audit_events,
    users,
)
from api_platform.infrastructure.identity_tokens import SqlTokenWork
from api_platform.infrastructure.token_security import CredentialTokenSecurity

pytestmark = pytest.mark.integration


async def new_device(engine, creator=None):
    if creator is None:
        creator = (await add_user(engine))["id"]
    async with engine.connect() as conn:
        role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "api_user"))
    subject = await add_user(engine, principal_type="machine", role_id=role, password_hash=None)
    await bind(engine, subject["id"], creator, "presence_" + uuid4().hex)
    return subject["id"]


async def assert_intact(engine, subject, revision="0014_open_field_limits"):
    async with engine.connect() as conn:
        assert await conn.scalar(sa.text("SELECT version_num FROM alembic_version")) == revision
        assert await conn.scalar(sa.select(devices.c.id).where(devices.c.id == subject)) == subject
        assert await conn.scalar(sa.select(sa.func.count()).select_from(permissions)) == 32


async def test_exact_presence_seeds_and_unused_round_trip(identity_engine):
    async with identity_engine.begin() as conn:
        rows = (
            await conn.execute(
                sa.select(roles.c.code, permissions.c.code, permissions.c.machine_allowed)
                .select_from(roles.join(role_permissions).join(permissions))
                .where(permissions.c.code.in_(["device.heartbeat", "device.presence.read"]))
            )
        ).all()
        assert set(rows) == {
            ("super_admin", "device.presence.read", False),
            ("super_admin", "device.heartbeat", True),
            ("api_user", "device.heartbeat", True),
        }
        await conn.run_sync(lambda sync: migrate(sync, "0004_device_foundation", downgrade=True))
        assert "device_presence" not in await conn.run_sync(
            lambda sync: sa.inspect(sync).get_table_names()
        )
        assert await conn.scalar(sa.select(sa.func.count()).select_from(permissions)) == 24
        await conn.run_sync(lambda sync: migrate(sync, "head"))
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_presence)) == 0
        assert await conn.scalar(sa.select(sa.func.count()).select_from(permissions)) == 32


@pytest.mark.parametrize(
    "changes", [{"auth_epoch": 0}, {"last_heartbeat_at": None}, {"device_id": uuid4()}]
)
async def test_presence_constraints_and_no_partial_row(identity_engine, changes):
    subject = await new_device(identity_engine)
    values = dict(device_id=subject, auth_epoch=1, last_heartbeat_at=datetime.now(UTC))
    with pytest.raises(IntegrityError):
        async with identity_engine.begin() as conn:
            await conn.execute(device_presence.insert().values(**(values | changes)))
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_presence)) == 0
        assert await conn.scalar(sa.select(devices.c.revision).where(devices.c.id == subject)) == 1


async def test_one_observation_under_concurrent_inserts_and_no_management_side_effects(
    identity_engine,
):
    subject = await new_device(identity_engine)
    async with identity_engine.connect() as conn:
        before = (
            (await conn.execute(sa.select(devices).where(devices.c.id == subject))).mappings().one()
        )
        user_before = (
            (await conn.execute(sa.select(users).where(users.c.id == subject))).mappings().one()
        )
        audits = await conn.scalar(sa.select(sa.func.count()).select_from(security_audit_events))

    async def write():
        try:
            async with identity_engine.begin() as conn:
                await conn.execute(
                    device_presence.insert().values(
                        device_id=subject, auth_epoch=1, last_heartbeat_at=datetime.now(UTC)
                    )
                )
            return True
        except IntegrityError:
            return False

    results = await asyncio.gather(write(), write())
    assert sorted(results) == [False, True]
    with pytest.raises(IntegrityError):
        async with identity_engine.begin() as conn:
            await conn.execute(devices.delete().where(devices.c.id == subject))
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_presence)) == 1
        assert dict(
            (await conn.execute(sa.select(devices).where(devices.c.id == subject))).mappings().one()
        ) == dict(before)
        assert dict(
            (await conn.execute(sa.select(users).where(users.c.id == subject))).mappings().one()
        ) == dict(user_before)
        assert (
            await conn.scalar(sa.select(sa.func.count()).select_from(security_audit_events))
            == audits
        )


async def test_used_presence_downgrade_retains_fact_and_schema(identity_engine):
    subject = await new_device(identity_engine)
    async with identity_engine.begin() as conn:
        await conn.execute(
            device_presence.insert().values(
                device_id=subject, auth_epoch=1, last_heartbeat_at=datetime.now(UTC)
            )
        )
    with pytest.raises(RuntimeError, match="unused feature"):
        async with identity_engine.begin() as conn:
            await conn.run_sync(
                lambda sync: migrate(sync, "0004_device_foundation", downgrade=True)
            )
    await assert_intact(identity_engine, subject)
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(device_presence.c.device_id)) == subject


async def test_nonstandard_role_reference_rejects_downgrade(identity_engine):
    subject = await new_device(identity_engine)
    async with identity_engine.begin() as conn:
        role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "admin"))
        permission = await conn.scalar(
            sa.select(permissions.c.id).where(permissions.c.code == "device.heartbeat")
        )
        await conn.execute(role_permissions.insert().values(role_id=role, permission_id=permission))
    with pytest.raises(RuntimeError, match="unused feature"):
        async with identity_engine.begin() as conn:
            await conn.run_sync(
                lambda sync: migrate(sync, "0004_device_foundation", downgrade=True)
            )
    await assert_intact(identity_engine, subject)


@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
async def test_retained_snapshot_cannot_bypass_downgrade_guards(identity_engine, isolation):
    subject = await new_device(identity_engine)
    async with identity_engine.connect() as conn:
        await conn.execution_options(isolation_level=isolation)
        with pytest.raises(RuntimeError, match="READ COMMITTED"):
            async with conn.begin():
                await conn.run_sync(
                    lambda sync: migrate(sync, "0004_device_foundation", downgrade=True)
                )
    await assert_intact(identity_engine, subject)


async def test_real_token_intersection_binding_mask_and_referenced_downgrade(
    identity_engine, session_case
):
    case = session_case
    subject = await new_device(identity_engine, case["user"])
    async with identity_engine.begin() as conn:
        await conn.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == case["session"])
            .values(reauthenticated_at=datetime.now(UTC))
        )

    async def issue(target, enabled, scopes=frozenset({"device.heartbeat"})):
        return await issue_token(
            lambda: SqlTokenWork(case["factory"]),
            CredentialTokenSecurity(),
            actor=ActorReference(case["user"], case["session"]),
            target_id=target,
            name="fixture-heartbeat",
            scopes=scopes,
            presence_enabled=enabled,
        )

    with pytest.raises(IdentityForbidden):
        await issue(subject, False)
    async with identity_engine.connect() as conn:
        ordinary_role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "api_user"))
    ordinary = await add_user(
        identity_engine, principal_type="machine", role_id=ordinary_role, password_hash=None
    )
    with pytest.raises(IdentityForbidden):
        await issue(ordinary["id"], True)
    issued = await issue(subject, True)

    async def authenticate(value):
        return await authenticate_token(
            lambda: SqlTokenWork(case["factory"]),
            CredentialTokenSecurity(),
            Mock(check=AsyncMock()),
            value=value,
        )

    accepted = await authenticate(issued.token)
    assert accepted.device_managed and accepted.permissions == frozenset({"device.heartbeat"})
    old = await issue(subject, True, frozenset({"profile.read"}))
    assert (await authenticate(old.token)).permissions == frozenset({"profile.read"})
    # Even a directly inserted, previously granted token cannot impersonate a bound device.
    async with identity_engine.begin() as conn:
        await conn.execute(
            api_tokens.update()
            .where(api_tokens.c.id == issued.metadata.id)
            .values(user_id=ordinary["id"])
        )
    assert (await authenticate(issued.token)).permissions == frozenset()
    with pytest.raises(RuntimeError, match="unused feature"):
        async with identity_engine.begin() as conn:
            await conn.run_sync(
                lambda sync: migrate(sync, "0004_device_foundation", downgrade=True)
            )
    await assert_intact(identity_engine, subject)


@pytest.mark.parametrize("fact", ["presence", "scope"])
async def test_downgrade_waits_for_inflight_observation_or_token_scope(
    identity_engine, session_case, fact
):
    case = session_case
    subject = await new_device(identity_engine, case["user"])
    token_id = uuid4()
    async with identity_engine.begin() as conn:
        now = datetime.now(UTC)
        await conn.execute(
            api_tokens.insert().values(
                id=token_id,
                user_id=subject,
                name="fixture",
                secret_digest=bytes(32),
                created_at=now,
                expires_at=now + timedelta(days=1),
                created_by=case["user"],
            )
        )
        permission = await conn.scalar(
            sa.select(permissions.c.id).where(permissions.c.code == "device.heartbeat")
        )
    # Undo the newer, unrelated revisions first so the observed downgrade starts at the
    # device revisions this test is about, not behind other migrations' own lock waits.
    async with identity_engine.begin() as conn:
        await conn.run_sync(lambda sync: migrate(sync, "0006_device_tasks", downgrade=True))
    reached = asyncio.Event()

    def observe(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("LOCK TABLE devices"):
            reached.set()

    async def down():
        async with identity_engine.begin() as conn:
            await conn.run_sync(
                lambda sync: migrate(sync, "0004_device_foundation", downgrade=True)
            )

    sa.event.listen(identity_engine.sync_engine, "before_cursor_execute", observe)
    task = None
    try:
        async with identity_engine.connect() as writer:
            await writer.begin()
            await writer.execute(sa.select(devices.c.id).where(devices.c.id == subject))
            if fact == "presence":
                await writer.execute(
                    device_presence.insert().values(
                        device_id=subject, auth_epoch=1, last_heartbeat_at=datetime.now(UTC)
                    )
                )
            else:
                await writer.execute(
                    api_token_permissions.insert().values(
                        token_id=token_id, permission_id=permission
                    )
                )
            task = asyncio.create_task(down())
            await asyncio.wait_for(reached.wait(), 10)
            assert not task.done()
            await writer.commit()
            with pytest.raises(RuntimeError, match="unused feature"):
                await task
        # The newer revisions were undone before the observed downgrade.
        await assert_intact(identity_engine, subject, "0006_device_tasks")
        async with identity_engine.connect() as conn:
            table = device_presence if fact == "presence" else api_token_permissions
            assert await conn.scalar(sa.select(sa.func.count()).select_from(table)) == 1
    finally:
        if task is not None:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        sa.event.remove(identity_engine.sync_engine, "before_cursor_execute", observe)
