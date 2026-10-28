"""Real PostgreSQL 17 feature constraints, binding restoration and lock compatibility."""

import asyncio
import itertools
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from identity_support import migrate
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_data_foundation import keys
from test_identity_migrations import add_user

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.infrastructure.data_keys import register_bindings, validate_bindings
from api_platform.infrastructure.data_schema import (
    OPEN_ROUTE_ID,
    data_key_bindings,
    data_records,
    data_types,
)
from api_platform.infrastructure.identity_schema import (
    api_token_permissions,
    api_tokens,
    permissions,
    role_permissions,
    roles,
)

pytestmark = pytest.mark.integration


async def setup_type(engine: AsyncEngine) -> dict[str, object]:
    owner = await add_user(engine)
    sessions = async_sessionmaker(engine)
    async with sessions() as session, session.begin():
        await register_bindings(session, keys())
    now = datetime.now(UTC)
    type_data = dict(
        id=uuid4(),
        code="type_" + uuid4().hex,
        name="Test data",
        status="active",
        revision=1,
        route_id=OPEN_ROUTE_ID,
        frozen_at=now,
        definition={},
        canonical_version="jcs-1",
        dedup_purpose="dedup",
        dedup_key_id="d1",
        creator_id=owner["id"],
        created_at=now,
        updated_at=now,
    )
    async with engine.begin() as connection:
        await connection.execute(data_types.insert().values(**type_data))
    return dict(type_id=type_data["id"], owner_id=owner["id"])


# Record numbers must be unique per model; one global counter satisfies every test.
SEQUENCE = itertools.count(1)


def candidate(context: dict[str, object]) -> dict[str, object]:
    return dict(
        id=uuid4(),
        **context,
        submission_id=uuid4(),
        seq=next(SEQUENCE),
        fingerprint=bytes(32),
        encryption_purpose="encryption",
        encryption_key_id="e1",
        nonce=uuid4().bytes[:12],
        ciphertext=bytes(16),
        payload_format="aes256gcm-1",
        projection={},
        created_at=datetime.now(UTC),
    )


async def test_binding_registration_idempotence_and_wrong_material(
    identity_engine: AsyncEngine,
) -> None:
    sessions = async_sessionmaker(identity_engine)
    async with sessions() as session, session.begin():
        with pytest.raises(DataUnavailableError):
            await validate_bindings(session, keys())
    for _ in range(2):
        async with sessions() as session, session.begin():
            await register_bindings(session, keys())
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(data_key_bindings)) == 2
        )
    changed = replace(keys(), encryption={"e1": bytes(range(64, 96))})
    with pytest.raises(DataUnavailableError):
        async with sessions() as session, session.begin():
            await register_bindings(session, changed)
    alias = replace(keys(), encryption={"e2": keys().encryption["e1"]}, active_encryption_id="e2")
    with pytest.raises(DataUnavailableError):
        async with sessions() as session, session.begin():
            await register_bindings(session, alias)
    for operation in (
        data_key_bindings.update().values(registered_at=datetime.now(UTC)),
        data_key_bindings.delete(),
    ):
        with pytest.raises(DBAPIError):
            async with identity_engine.begin() as connection:
                await connection.execute(operation)


async def test_missing_historical_key_refuses_startup(identity_engine: AsyncEngine) -> None:
    await setup_type(identity_engine)
    replacement = replace(keys(), dedup={"d2": bytes(range(64, 96))}, active_dedup_id="d2")
    sessions = async_sessionmaker(identity_engine)
    with pytest.raises(DataUnavailableError):
        async with sessions() as session, session.begin():
            await register_bindings(session, replacement)
    async with sessions() as session, session.begin():
        await validate_bindings(session, keys())


@pytest.mark.parametrize(
    "changes",
    [
        {"fingerprint": b"short"},
        {"nonce": b"short"},
        {"ciphertext": b"short"},
        {"projection": []},
        {"encryption_purpose": "dedup"},
        {"encryption_key_id": "missing"},
        {"payload_format": "unsupported"},
        {"owner_id": uuid4()},
    ],
)
async def test_record_constraints(identity_engine: AsyncEngine, changes: dict[str, object]) -> None:
    record = candidate(await setup_type(identity_engine))
    record.update(changes)
    with pytest.raises(IntegrityError):
        async with identity_engine.begin() as connection:
            await connection.execute(data_records.insert().values(**record))
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 0


async def test_unique_constraints_are_independent(identity_engine: AsyncEngine) -> None:
    context = await setup_type(identity_engine)
    record = candidate(context)
    async with identity_engine.begin() as connection:
        await connection.execute(data_records.insert().values(**record))
    collisions = [
        dict(
            fingerprint=bytes([1]) * 32,
            nonce=uuid4().bytes[:12],
            submission_id=record["submission_id"],
        ),
        dict(fingerprint=record["fingerprint"], nonce=uuid4().bytes[:12], submission_id=uuid4()),
        dict(fingerprint=bytes([1]) * 32, nonce=record["nonce"], submission_id=uuid4()),
    ]
    for changes in collisions:
        with pytest.raises(IntegrityError):
            async with identity_engine.begin() as connection:
                await connection.execute(
                    data_records.insert().values(
                        **{**record, "id": uuid4(), "seq": record["seq"] + 1000, **changes}
                    )
                )
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 1


async def test_concurrent_fingerprint_constraint_commits_once(identity_engine: AsyncEngine) -> None:
    from sqlalchemy.dialects.postgresql import insert

    context = await setup_type(identity_engine)

    async def write() -> object:
        async with identity_engine.begin() as connection:
            return await connection.scalar(
                insert(data_records)
                .values(**candidate(context))
                .on_conflict_do_nothing(constraint="uq_data_records_fingerprint")
                .returning(data_records.c.id)
            )

    results = await asyncio.gather(*(write() for _ in range(8)))
    assert sum(value is not None for value in results) == 1
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 1


async def test_shared_type_locks_coexist_and_block_pause(identity_engine: AsyncEngine) -> None:
    context = await setup_type(identity_engine)
    statement = (
        sa.select(data_types.c.id)
        .where(data_types.c.id == context["type_id"])
        .with_for_update(read=True)
    )
    async with identity_engine.connect() as first, first.begin():
        await first.execute(statement)
        async with identity_engine.connect() as second, second.begin():
            await second.execute(sa.text("SET LOCAL lock_timeout = '200ms'"))
            assert await second.scalar(statement) == context["type_id"]
        with pytest.raises(DBAPIError):
            async with identity_engine.begin() as writer:
                await writer.execute(sa.text("SET LOCAL lock_timeout = '200ms'"))
                await writer.execute(
                    data_types.update()
                    .where(data_types.c.id == context["type_id"])
                    .values(status="paused")
                )
    async with identity_engine.begin() as writer:
        await writer.execute(
            data_types.update().where(data_types.c.id == context["type_id"]).values(status="paused")
        )


async def test_data_grants_and_downgrade_guard(identity_engine: AsyncEngine) -> None:
    async with identity_engine.connect() as connection:
        grants = (
            await connection.execute(
                sa.select(roles.c.code, permissions.c.code)
                .select_from(roles.join(role_permissions).join(permissions))
                .where(
                    permissions.c.code.in_(
                        {
                            "data.type.read",
                            "data.type.manage",
                            "data.submit",
                            "data.read",
                            "data.payload.read",
                        }
                    )
                )
            )
        ).all()
        assert len(grants) == 17
        assert [
            (role, permission) for role, permission in grants if permission == "data.type.manage"
        ] == [("super_admin", "data.type.manage")]
    await setup_type(identity_engine)
    with pytest.raises(RuntimeError, match="unused feature"):
        async with identity_engine.begin() as connection:
            await connection.run_sync(lambda sync: migrate(sync, "0001_identity", downgrade=True))
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_types)) == 1


async def test_upgrade_preserves_existing_token_scope_and_scope_blocks_downgrade(
    identity_engine: AsyncEngine,
) -> None:
    owner = await add_user(identity_engine)
    token_id = uuid4()
    now = datetime.now(UTC)
    async with identity_engine.begin() as connection:
        await connection.execute(
            api_tokens.insert().values(
                id=token_id,
                user_id=owner["id"],
                name="Scope compatibility fixture",
                secret_digest=uuid4().bytes + uuid4().bytes,
                created_at=now,
                expires_at=now + timedelta(days=1),
                created_by=owner["id"],
                revoked_at=None,
            )
        )
        profile = await connection.scalar(
            sa.select(permissions.c.id).where(permissions.c.code == "profile.read")
        )
        await connection.execute(
            api_token_permissions.insert().values(token_id=token_id, permission_id=profile)
        )
        await connection.run_sync(lambda sync: migrate(sync, "0001_identity", downgrade=True))
        assert await connection.scalar(sa.select(sa.func.count()).select_from(permissions)) == 13
        await connection.run_sync(lambda sync: migrate(sync, "head"))
        scopes = (
            (
                await connection.execute(
                    sa.select(permissions.c.code)
                    .join(
                        api_token_permissions,
                        permissions.c.id == api_token_permissions.c.permission_id,
                    )
                    .where(api_token_permissions.c.token_id == token_id)
                )
            )
            .scalars()
            .all()
        )
        assert scopes == ["profile.read"]
        data_permission = await connection.scalar(
            sa.select(permissions.c.id).where(permissions.c.code == "data.read")
        )
        await connection.execute(
            api_token_permissions.insert().values(token_id=token_id, permission_id=data_permission)
        )
    with pytest.raises(RuntimeError, match="unused feature"):
        async with identity_engine.begin() as connection:
            await connection.run_sync(lambda sync: migrate(sync, "0001_identity", downgrade=True))
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(permissions)) == 32
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(api_token_permissions))
            == 2
        )
