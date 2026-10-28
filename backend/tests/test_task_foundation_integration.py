"""Real PostgreSQL 17 task constraints and immutable key metadata, in isolated schemas only."""

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from identity_support import migrate
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from test_device_presence_foundation_integration import new_device
from test_identity_migrations import add_user
from test_session_integration import session_case as session_case

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    authenticate_token,
    issue_token,
)
from api_platform.application.task_crypto import TaskPayloadContext
from api_platform.domain.task_rules import TASK_ACTIONS, TASK_MACHINE_ACTIONS, TaskUnavailableError
from api_platform.infrastructure.data_crypto import KeyRing
from api_platform.infrastructure.data_json import JcsCanonicalizer
from api_platform.infrastructure.data_keys import register_bindings
from api_platform.infrastructure.data_schema import data_key_bindings
from api_platform.infrastructure.identity_schema import (
    api_tokens,
    auth_sessions,
    permissions,
    role_permissions,
    roles,
)
from api_platform.infrastructure.identity_tokens import SqlTokenWork
from api_platform.infrastructure.task_crypto import AeadTaskProtector, TaskKeyRing
from api_platform.infrastructure.task_keys import register_task_bindings, validate_task_bindings
from api_platform.infrastructure.task_schema import (
    device_task_payloads,
    device_task_pull_requests,
    device_tasks,
)
from api_platform.infrastructure.token_security import CredentialTokenSecurity

pytestmark = pytest.mark.integration
RING = TaskKeyRing({"task_a": b"T" * 32}, "task_a")


async def setup(engine):
    creator = (await add_user(engine))["id"]
    device = await new_device(engine, creator)
    async with AsyncSession(engine) as session, session.begin():
        await register_task_bindings(session, RING)
    return creator, device


def queued(creator, device):
    now = datetime.now(UTC)
    return dict(
        id=uuid4(),
        device_id=device,
        created_by=creator,
        task_type="unit_task",
        task_version=1,
        timeout_seconds=30,
        created_at=now,
        updated_at=now,
    )


def payload(task, kind="input", **changes):
    ctx = TaskPayloadContext(
        task["id"],
        task["device_id"],
        task["task_type"],
        task["task_version"],
        kind,
        task.get("instance_id"),
        task.get("report_id") if kind == "result" else None,
        "task_a",
    )
    value = AeadTaskProtector(RING, JcsCanonicalizer()).encrypt({"value": 1}, ctx)
    return (
        dict(
            task_id=task["id"],
            kind=kind,
            key_purpose="task_encryption",
            key_id="task_a",
            nonce=value.nonce,
            ciphertext=value.ciphertext,
            created_at=task["updated_at"],
        )
        | changes
    )


async def insert(engine, task):
    async with engine.begin() as conn:
        await conn.execute(device_tasks.insert().values(**task))
        await conn.execute(device_task_payloads.insert().values(**payload(task)))


async def test_exact_task_seeds_and_unused_down_up_roundtrip(identity_engine):
    async with identity_engine.begin() as conn:
        rows = (
            await conn.execute(
                sa.select(roles.c.code, permissions.c.code, permissions.c.machine_allowed)
                .select_from(roles.join(role_permissions).join(permissions))
                .where(permissions.c.code.in_(TASK_ACTIONS))
            )
        ).all()
        assert set(rows) == (
            {("super_admin", code, code in TASK_MACHINE_ACTIONS) for code in TASK_ACTIONS}
            | {("api_user", code, True) for code in TASK_MACHINE_ACTIONS}
        )
        assert len(rows) == 10
        await conn.run_sync(lambda sync: migrate(sync, "0005_device_presence", downgrade=True))
        assert "device_tasks" not in await conn.run_sync(
            lambda sync: sa.inspect(sync).get_table_names()
        )
        assert await conn.scalar(sa.select(sa.func.count()).select_from(permissions)) == 26
        await conn.run_sync(lambda sync: migrate(sync, "head"))
        assert await conn.scalar(sa.select(sa.func.count()).select_from(permissions)) == 32


async def test_input_foreign_key_is_deferred_but_required_at_commit(identity_engine):
    creator, device = await setup(identity_engine)
    task = queued(creator, device)
    with pytest.raises(IntegrityError):
        async with identity_engine.begin() as conn:
            await conn.execute(device_tasks.insert().values(**task))
            assert await conn.scalar(sa.select(sa.func.count()).select_from(device_tasks)) == 1
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_tasks)) == 0
    await insert(identity_engine, task)


@pytest.mark.parametrize(
    "changes",
    [
        {"timeout_seconds": 29},
        {"task_type": "Bad"},
        {"status": "running"},
        {"revision": 0},
        {"review_required": True},
    ],
)
async def test_task_facts_reject_invalid_combinations_atomically(identity_engine, changes):
    creator, device = await setup(identity_engine)
    task = queued(creator, device) | changes
    with pytest.raises(IntegrityError):
        await insert(identity_engine, task)
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_tasks)) == 0
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_task_payloads)) == 0


async def test_one_inflight_under_independent_concurrent_transactions(identity_engine):
    creator, device = await setup(identity_engine)
    pair = [queued(creator, device), queued(creator, device)]
    for task in pair:
        await insert(identity_engine, task)

    async def deliver(task):
        try:
            async with identity_engine.begin() as conn:
                await conn.execute(
                    device_tasks.update()
                    .where(device_tasks.c.id == task["id"])
                    .values(
                        status="delivered",
                        delivery_id=uuid4(),
                        delivered_at=datetime.now(UTC),
                        delivery_epoch=1,
                        updated_at=datetime.now(UTC),
                        revision=2,
                    )
                )
            return True
        except IntegrityError:
            return False

    assert sorted(await asyncio.gather(*(deliver(task) for task in pair))) == [False, True]
    async with identity_engine.connect() as conn:
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(device_tasks)
                .where(device_tasks.c.status == "delivered")
            )
            == 1
        )


async def test_result_reference_and_nonce_are_enforced_across_payload_kinds(identity_engine):
    creator, device = await setup(identity_engine)
    task = queued(creator, device)
    await insert(identity_engine, task)
    now = datetime.now(UTC)
    values = dict(
        status="failed",
        revision=2,
        delivery_id=uuid4(),
        delivered_at=now,
        delivery_epoch=1,
        report_id=uuid4(),
        report_outcome="rejected",
        reported_at=now,
        terminal_at=now,
        updated_at=now,
        result_kind="result",
    )
    with pytest.raises(IntegrityError):
        async with identity_engine.begin() as conn:
            await conn.execute(
                device_tasks.update().where(device_tasks.c.id == task["id"]).values(**values)
            )
    async with identity_engine.connect() as conn:
        old = (
            (
                await conn.execute(
                    sa.select(device_task_payloads).where(
                        device_task_payloads.c.task_id == task["id"]
                    )
                )
            )
            .mappings()
            .one()
        )
    with pytest.raises(IntegrityError):
        async with identity_engine.begin() as conn:
            await conn.execute(
                device_task_payloads.insert().values(
                    **payload(task | values, "result", nonce=old["nonce"])
                )
            )
    async with identity_engine.begin() as conn:
        await conn.execute(device_task_payloads.insert().values(**payload(task | values, "result")))
        await conn.execute(
            device_tasks.update().where(device_tasks.c.id == task["id"]).values(**values)
        )


async def test_pull_reference_cannot_cross_device_and_empty_outcome_cannot_hide_reference(
    identity_engine,
):
    creator, device = await setup(identity_engine)
    other = await new_device(identity_engine, creator)
    task = queued(creator, device)
    now = datetime.now(UTC)
    task |= dict(
        status="delivered",
        revision=2,
        delivery_id=uuid4(),
        delivered_at=now,
        delivery_epoch=1,
        updated_at=now,
    )
    await insert(identity_engine, task)
    for changes in [{"device_id": other}, {"outcome": "no_task"}]:
        with pytest.raises(IntegrityError):
            async with identity_engine.begin() as conn:
                await conn.execute(
                    device_task_pull_requests.insert().values(
                        **(
                            dict(
                                device_id=device,
                                pull_id=uuid4(),
                                outcome="existing",
                                task_id=task["id"],
                                delivery_id=task["delivery_id"],
                                created_at=now,
                            )
                            | changes
                        )
                    )
                )


async def test_key_registration_concurrency_mismatch_and_cross_purpose_material_alias(
    identity_engine,
):
    async def register():
        async with AsyncSession(identity_engine) as session, session.begin():
            await register_task_bindings(session, RING)

    await asyncio.gather(register(), register())
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(data_key_bindings)) == 1
    with pytest.raises(TaskUnavailableError):
        async with AsyncSession(identity_engine) as session, session.begin():
            await register_task_bindings(session, TaskKeyRing({"task_a": b"X" * 32}, "task_a"))
    with pytest.raises(DataUnavailableError):
        async with AsyncSession(identity_engine) as session, session.begin():
            await register_bindings(
                session, KeyRing({"old": b"T" * 32}, {"dedup": b"D" * 32}, "old", "dedup")
            )
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(data_key_bindings)) == 1


async def test_historical_task_key_is_required_even_after_active_key_changes(identity_engine):
    creator, device = await setup(identity_engine)
    await insert(identity_engine, queued(creator, device))
    newer = TaskKeyRing({"new": b"N" * 32}, "new")
    with pytest.raises(TaskUnavailableError):
        async with AsyncSession(identity_engine) as session, session.begin():
            await register_task_bindings(session, newer)
    async with AsyncSession(identity_engine) as session, session.begin():
        await validate_task_bindings(session, RING)


@pytest.mark.parametrize("usage", ["key", "pull", "role"])
async def test_used_task_foundation_cannot_be_downgraded(identity_engine, usage):
    if usage == "key":
        async with AsyncSession(identity_engine) as session, session.begin():
            await register_task_bindings(session, RING)
    elif usage == "pull":
        creator = (await add_user(identity_engine))["id"]
        device = await new_device(identity_engine, creator)
        async with identity_engine.begin() as conn:
            await conn.execute(
                device_task_pull_requests.insert().values(
                    device_id=device,
                    pull_id=uuid4(),
                    outcome="no_task",
                    created_at=datetime.now(UTC),
                )
            )
    else:
        async with identity_engine.begin() as conn:
            role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "admin"))
            permission = await conn.scalar(
                sa.select(permissions.c.id).where(permissions.c.code == "task.read")
            )
            await conn.execute(
                role_permissions.insert().values(role_id=role, permission_id=permission)
            )
    with pytest.raises(RuntimeError, match="unused feature"):
        async with identity_engine.begin() as conn:
            await conn.run_sync(lambda sync: migrate(sync, "0005_device_presence", downgrade=True))
    async with identity_engine.connect() as conn:
        assert (
            await conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
            == "0012_route_states_lease"
        )
        assert await conn.scalar(sa.select(sa.func.count()).select_from(permissions)) == 32


@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
async def test_old_snapshot_cannot_bypass_task_downgrade(identity_engine, isolation):
    async with identity_engine.connect() as conn:
        await conn.execution_options(isolation_level=isolation)
        with pytest.raises(RuntimeError, match="READ COMMITTED"):
            async with conn.begin():
                await conn.run_sync(
                    lambda sync: migrate(sync, "0005_device_presence", downgrade=True)
                )


async def test_real_task_token_binding_no_old_scope_upgrade_and_referenced_downgrade(
    identity_engine, session_case
):
    case = session_case
    device = await new_device(identity_engine, case["user"])
    async with identity_engine.begin() as conn:
        await conn.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == case["session"])
            .values(reauthenticated_at=datetime.now(UTC))
        )
        machine_role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "api_user"))
    ordinary = await add_user(
        identity_engine, principal_type="machine", role_id=machine_role, password_hash=None
    )

    async def issue(target, enabled, scopes=TASK_MACHINE_ACTIONS):
        return await issue_token(
            lambda: SqlTokenWork(case["factory"]),
            CredentialTokenSecurity(),
            actor=ActorReference(case["user"], case["session"]),
            target_id=target,
            name="task fixture",
            scopes=scopes,
            tasks_enabled=enabled,
        )

    with pytest.raises(IdentityForbidden):
        await issue(device, False)
    with pytest.raises(IdentityForbidden):
        await issue(ordinary["id"], True)
    value = await issue(device, True)

    async def authenticate(token):
        return await authenticate_token(
            lambda: SqlTokenWork(case["factory"]),
            CredentialTokenSecurity(),
            Mock(check=AsyncMock()),
            value=token,
        )

    assert (await authenticate(value.token)).permissions == TASK_MACHINE_ACTIONS
    old = await issue(device, True, frozenset({"profile.read"}))
    assert (await authenticate(old.token)).permissions == frozenset({"profile.read"})
    async with identity_engine.begin() as conn:
        await conn.execute(
            api_tokens.update()
            .where(api_tokens.c.id == value.metadata.id)
            .values(user_id=ordinary["id"])
        )
    assert not (await authenticate(value.token)).permissions
    with pytest.raises(RuntimeError, match="unused feature"):
        async with identity_engine.begin() as conn:
            await conn.run_sync(lambda sync: migrate(sync, "0005_device_presence", downgrade=True))


async def test_downgrade_waits_for_committed_task_key_registration(identity_engine):
    reached = asyncio.Event()

    def observe(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("LOCK TABLE data_key_bindings"):
            reached.set()

    async def down():
        async with identity_engine.begin() as conn:
            await conn.run_sync(lambda sync: migrate(sync, "0005_device_presence", downgrade=True))

    sa.event.listen(identity_engine.sync_engine, "before_cursor_execute", observe)
    task = None
    try:
        async with AsyncSession(identity_engine) as writer, writer.begin():
            await register_task_bindings(writer, RING)
            task = asyncio.create_task(down())
            await asyncio.wait_for(reached.wait(), 10)
            assert not task.done()
        with pytest.raises(RuntimeError, match="unused feature"):
            await asyncio.wait_for(task, 10)
        async with AsyncSession(identity_engine) as session, session.begin():
            await validate_task_bindings(session, RING)
    finally:
        sa.event.remove(identity_engine.sync_engine, "before_cursor_execute", observe)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
