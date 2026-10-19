"""Real PostgreSQL tests confined to fresh, randomly named test schemas."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from identity_support import migrate
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from api_platform.infrastructure.identity_schema import (
    auth_sessions,
    identity_guard,
    metadata,
    permissions,
    refresh_credentials,
    role_permissions,
    roles,
    users,
)

pytestmark = pytest.mark.integration


async def add_user(engine: AsyncEngine, **changes: object) -> dict[str, object]:
    now = datetime.now(UTC)
    async with engine.begin() as connection:
        role = await connection.scalar(sa.select(roles.c.id).where(roles.c.code == "user"))
        data: dict[str, object] = dict(
            id=uuid4(),
            username="user_" + uuid4().hex,
            display_name="Test user",
            principal_type="human",
            role_id=role,
            status="active",
            password_hash="test-hash-only",
            must_change_password=False,
            password_expires_at=None,
            auth_epoch=1,
            created_at=now,
            updated_at=now,
        )
        data.update(changes)
        await connection.execute(users.insert().values(**data))
    return data


async def test_migration_seeds_round_trip_and_mapping(identity_engine: AsyncEngine) -> None:
    async with identity_engine.begin() as connection:
        tables = await connection.run_sync(lambda sync: sa.inspect(sync).get_table_names())
        assert set(tables) == set(metadata.tables) | {"alembic_version"}
        assert await connection.scalar(sa.select(sa.func.count()).select_from(users)) == 0
        assert await connection.scalar(sa.select(sa.func.count()).select_from(roles)) == 4
        assert await connection.scalar(sa.select(sa.func.count()).select_from(permissions)) == 32
        assert await connection.scalar(sa.select(identity_guard.c.bootstrapped_at)) is None
        diffs = await connection.run_sync(
            lambda sync: compare_metadata(MigrationContext.configure(sync), metadata)
        )
        assert diffs == []
        machine_actions = (
            (
                await connection.execute(
                    sa.select(permissions.c.code)
                    .select_from(roles.join(role_permissions).join(permissions))
                    .where(roles.c.code == "api_user")
                )
            )
            .scalars()
            .all()
        )
        assert set(machine_actions) == {
            "profile.read",
            "device.heartbeat",
            "task.read",
            "task.payload.read",
            "task.pull",
            "task.execute",
            "data.type.read",
            "data.submit",
            "data.read",
            "data.payload.read",
            "data.claim",
            "data.claim.read",
            "data.claim.payload.read",
        }
        await connection.run_sync(lambda sync: migrate(sync, "base", downgrade=True))
        tables = await connection.run_sync(lambda sync: sa.inspect(sync).get_table_names())
        assert tables == ["alembic_version"]
        await connection.run_sync(lambda sync: migrate(sync, "head"))
        assert await connection.scalar(sa.select(sa.func.count()).select_from(users)) == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"password_hash": None},
        {"principal_type": "machine"},
        {"auth_epoch": 0},
        {"username": "UPPERCASE"},
        {"must_change_password": True},
        {"status": "pending"},
    ],
)
async def test_invalid_identity_is_rejected(
    identity_engine: AsyncEngine, changes: dict[str, object]
) -> None:
    with pytest.raises(IntegrityError):
        await add_user(identity_engine, **changes)
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(users)) == 0


async def test_username_unique_and_machine_type_match(identity_engine: AsyncEngine) -> None:
    first = await add_user(identity_engine)
    with pytest.raises(IntegrityError):
        await add_user(identity_engine, username=first["username"])
    async with identity_engine.connect() as connection:
        role = await connection.scalar(sa.select(roles.c.id).where(roles.c.code == "api_user"))
    with pytest.raises(IntegrityError):
        await add_user(identity_engine, role_id=role)
    with pytest.raises(IntegrityError):
        await add_user(identity_engine, role_id=role, principal_type="machine")
    await add_user(identity_engine, role_id=role, principal_type="machine", password_hash=None)


async def test_refresh_partial_unique_under_concurrent_inserts(
    identity_engine: AsyncEngine,
) -> None:
    user = await add_user(identity_engine)
    now, sid = datetime.now(UTC), uuid4()
    async with identity_engine.begin() as connection:
        await connection.execute(
            auth_sessions.insert().values(
                id=sid,
                user_id=user["id"],
                auth_epoch=1,
                csrf_nonce=b"x" * 32,
                created_at=now,
                last_refreshed_at=now,
                idle_expires_at=now + timedelta(days=1),
                absolute_expires_at=now + timedelta(days=7),
            )
        )
    start = asyncio.Event()

    async def insert() -> bool:
        async with identity_engine.connect() as connection:
            await start.wait()
            try:
                async with connection.begin():
                    await connection.execute(
                        refresh_credentials.insert().values(
                            id=uuid4(),
                            session_id=sid,
                            secret_digest=os.urandom(32),
                            created_at=now,
                            expires_at=now + timedelta(days=1),
                        )
                    )
                return True
            except IntegrityError:
                return False

    first, second = asyncio.create_task(insert()), asyncio.create_task(insert())
    start.set()
    results = await asyncio.gather(first, second)
    assert sorted(results) == [False, True]
    async with identity_engine.begin() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(refresh_credentials))
            == 1
        )
        previous = (await connection.execute(sa.select(refresh_credentials))).mappings().one()
        await connection.execute(refresh_credentials.update().values(consumed_at=now))
        # History may remain, but duplicate secret digests are still forbidden.
        with pytest.raises(IntegrityError):
            async with connection.begin_nested():
                await connection.execute(
                    refresh_credentials.insert().values(
                        id=uuid4(),
                        session_id=sid,
                        secret_digest=previous["secret_digest"],
                        created_at=now,
                        expires_at=now + timedelta(days=1),
                    )
                )
        await connection.execute(
            refresh_credentials.insert().values(
                id=uuid4(),
                session_id=sid,
                secret_digest=os.urandom(32),
                created_at=now,
                expires_at=now + timedelta(days=1),
            )
        )
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(refresh_credentials))
            == 2
        )


async def test_guard_serializes_independent_transactions(identity_engine: AsyncEngine) -> None:
    async with identity_engine.connect() as first, identity_engine.connect() as second:
        async with first.begin(), second.begin():
            await first.execute(sa.select(identity_guard).with_for_update())
            await second.execute(sa.text("SET LOCAL lock_timeout = '100ms'"))
            from sqlalchemy.exc import DBAPIError

            with pytest.raises(DBAPIError) as failure:
                await second.execute(sa.select(identity_guard).with_for_update())
            assert failure.value.orig.sqlstate == "55P03"
