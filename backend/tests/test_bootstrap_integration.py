import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from api_platform.application.identity_bootstrap import BootstrapConflict, initialize_administrator
from api_platform.infrastructure.identity_bootstrap import SqlBootstrapRepository, SqlBootstrapWork
from api_platform.infrastructure.identity_schema import (
    identity_guard,
    roles,
    security_audit_events,
    users,
)
from api_platform.infrastructure.passwords import Argon2Passwords, PasswordWorker

pytestmark = pytest.mark.integration


async def test_two_bootstrap_processes_create_one_admin_and_audit(
    identity_engine: AsyncEngine,
) -> None:
    factory = async_sessionmaker(identity_engine, expire_on_commit=False)
    worker = PasswordWorker()
    passwords = Argon2Passwords(worker)
    password = "独立初始化安全口令 long original value"

    async def initialize() -> object:
        try:
            return await initialize_administrator(
                lambda: SqlBootstrapWork(factory),
                passwords,
                username="FIRST_ADMIN",
                display_name="Initial administrator",
                password=password,
            )
        except BootstrapConflict:
            return None

    try:
        results = await asyncio.gather(initialize(), initialize())
        assert sum(result is not None for result in results) == 1
        async with identity_engine.connect() as connection:
            records = (await connection.execute(sa.select(users))).mappings().all()
            assert len(records) == 1
            user = records[0]
            assert user["username"] == "first_admin" and user["status"] == "active"
            assert not user["must_change_password"] and user["password_expires_at"] is None
            role = await connection.scalar(
                sa.select(roles.c.code).where(roles.c.id == user["role_id"])
            )
            assert role == "super_admin"
            audit = (await connection.execute(sa.select(security_audit_events))).mappings().one()
            assert audit["action"] == "identity.bootstrap" and audit["target_id"] == user["id"]
            assert audit["details"] == {} and password not in str(audit)
            marker = await connection.scalar(sa.select(identity_guard.c.bootstrapped_at))
            assert marker is not None
        assert password not in user["password_hash"]
        assert await passwords.verify(password, user["password_hash"])
        with pytest.raises(BootstrapConflict):
            await initialize_administrator(
                lambda: SqlBootstrapWork(factory),
                passwords,
                username="other_admin",
                display_name="Other",
                password=password,
            )
    finally:
        await worker.aclose()


async def test_audit_failure_rolls_back_user_and_marker(
    identity_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = async_sessionmaker(identity_engine, expire_on_commit=False)
    monkeypatch.setattr(
        SqlBootstrapRepository,
        "add_bootstrap_audit",
        AsyncMock(side_effect=RuntimeError("audit failed")),
    )
    with pytest.raises(RuntimeError):
        await initialize_administrator(
            lambda: SqlBootstrapWork(factory),
            Mock(hash=AsyncMock(return_value="test-hash-only")),
            username="first_admin",
            display_name="First",
            password="not-stored",
        )
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(users)) == 0
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(security_audit_events))
            == 0
        )
        assert await connection.scalar(sa.select(identity_guard.c.bootstrapped_at)) is None


async def test_existing_identity_never_bootstraps_even_without_marker(
    identity_engine: AsyncEngine,
) -> None:
    factory = async_sessionmaker(identity_engine, expire_on_commit=False)
    passwords = Mock(hash=AsyncMock(return_value="test-hash-only"))
    await initialize_administrator(
        lambda: SqlBootstrapWork(factory),
        passwords,
        username="first_admin",
        display_name="First",
        password="not-stored",
    )
    async with identity_engine.begin() as connection:
        await connection.execute(identity_guard.update().values(bootstrapped_at=None))
    with pytest.raises(BootstrapConflict):
        await initialize_administrator(
            lambda: SqlBootstrapWork(factory),
            passwords,
            username="second_admin",
            display_name="Second",
            password="not-stored",
        )
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(users)) == 1


async def test_marker_blocks_bootstrap_after_users_removed(identity_engine: AsyncEngine) -> None:
    factory = async_sessionmaker(identity_engine, expire_on_commit=False)
    passwords = Mock(hash=AsyncMock(return_value="test-hash-only"))
    await initialize_administrator(
        lambda: SqlBootstrapWork(factory),
        passwords,
        username="first_admin",
        display_name="First",
        password="not-stored",
    )
    async with identity_engine.begin() as connection:
        # This fixture owns this disposable schema; simulate operator removal of its only account.
        await connection.execute(users.delete())
    with pytest.raises(BootstrapConflict):
        await initialize_administrator(
            lambda: SqlBootstrapWork(factory),
            passwords,
            username="second_admin",
            display_name="Second",
            password="not-stored",
        )


async def test_commit_failure_delivers_no_identity_and_rolls_back(
    identity_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = async_sessionmaker(identity_engine, expire_on_commit=False)
    monkeypatch.setattr(
        SqlBootstrapWork, "commit", AsyncMock(side_effect=RuntimeError("commit failed"))
    )
    with pytest.raises(RuntimeError):
        await initialize_administrator(
            lambda: SqlBootstrapWork(factory),
            Mock(hash=AsyncMock(return_value="test-hash-only")),
            username="first_admin",
            display_name="First",
            password="not-stored",
        )
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(users)) == 0
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(security_audit_events))
            == 0
        )
        assert await connection.scalar(sa.select(identity_guard.c.bootstrapped_at)) is None
