"""Local development stack: SQLite schema/seed, in-memory Redis stand-in, URL gating."""

from pathlib import Path

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import create_async_engine

from api_platform.bootstrap.settings import Settings
from api_platform.dev.memory_redis import MemoryRedis
from api_platform.dev.schema import create_sqlite_schema
from api_platform.dev.sqlite_compat import install_connection_hooks
from api_platform.infrastructure.identity_schema import (
    permissions,
    role_permissions,
    roles,
)


def test_sqlite_and_memory_redis_are_development_only() -> None:
    values = {"database_url": "sqlite+aiosqlite:///x.db", "redis_url": "memory://local"}
    assert Settings(environment="development", **values).environment == "development"
    for environment in ("test", "production"):
        with pytest.raises(ValidationError):
            Settings(environment=environment, **values)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Settings(
            environment="production",
            database_url="postgresql+asyncpg://u@h/d",
            redis_url="memory://local",
        )


async def test_sqlite_schema_is_created_once_with_the_fixed_seed(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'dev.db').as_posix()}")
    install_connection_hooks(engine.sync_engine)
    try:
        assert await create_sqlite_schema(engine) is True
        assert await create_sqlite_schema(engine) is False
        async with engine.connect() as connection:
            codes = {row[0] for row in await connection.execute(sa.select(roles.c.code))}
            assert codes == {"super_admin", "admin", "user", "api_user"}
            granted = {
                (role, permission)
                for role, permission in await connection.execute(
                    sa.select(roles.c.code, permissions.c.code)
                    .select_from(role_permissions)
                    .join(roles, roles.c.id == role_permissions.c.role_id)
                    .join(permissions, permissions.c.id == role_permissions.c.permission_id)
                )
            }
        assert ("super_admin", "data.type.manage") in granted
        assert ("admin", "data.type.manage") not in granted
        assert ("admin", "audit.read") not in granted
        assert ("user", "data.claim") in granted
        assert ("api_user", "user.read") not in granted
    finally:
        await engine.dispose()


async def test_sqlite_returns_timezone_aware_utc_values(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta, timezone

    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'tz.db').as_posix()}")
    install_connection_hooks(engine.sync_engine)
    table = sa.Table(
        "stamps", sa.MetaData(), sa.Column("at", sa.DateTime(timezone=True), nullable=False)
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(table.metadata.create_all)
            local = datetime(2026, 10, 24, 20, 0, tzinfo=timezone(timedelta(hours=8)))
            await connection.execute(table.insert().values(at=local))
            stored = await connection.scalar(sa.select(table.c.at))
            assert stored == datetime(2026, 10, 24, 12, 0, tzinfo=UTC)
            assert stored is not None and stored.utcoffset() == timedelta(0)
            earlier = await connection.scalar(
                sa.select(sa.func.count()).where(table.c.at < local + timedelta(seconds=1))
            )
            assert earlier == 1
    finally:
        await engine.dispose()


async def test_memory_redis_matches_the_scripts_the_platform_uses() -> None:
    redis = MemoryRedis()
    # failed-login counter
    for expected in (1, 2, 3):
        assert await redis.eval("INCR failed", 1, "k") == expected
    assert await redis.get("k") == "3"
    # fixed-window limiter allows `limit` calls then rejects
    script = "if count > tonumber(ARGV[1]) then return 0 end return 1"
    assert [await redis.eval(script, 1, "w", 2) for _ in range(3)] == [1, 1, 0]
    # prelogin: validate keeps the key, consume removes it, wrong digest never matches
    assert await redis.set("p", "digest", ex=60, nx=True) is True
    assert await redis.set("p", "other", ex=60, nx=True) is None
    consume = "local expected = GET"
    assert await redis.eval(consume, 1, "p", "wrong", "validate") == 0
    assert await redis.eval(consume, 1, "p", "digest", "validate") == 1
    assert await redis.eval(consume, 1, "p", "digest", "consume") == 1
    assert await redis.eval(consume, 1, "p", "digest", "consume") == 0
    await redis.aclose()


def test_reauthentication_is_required_unless_explicitly_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api_platform.application.reauthentication_policy import reauthentication_required

    monkeypatch.delenv("API_REAUTH_REQUIRED", raising=False)
    assert reauthentication_required() is True
    for value in ("", "true", "0", "no"):
        monkeypatch.setenv("API_REAUTH_REQUIRED", value)
        assert reauthentication_required() is True
    monkeypatch.setenv("API_REAUTH_REQUIRED", "false")
    assert reauthentication_required() is False


async def test_older_local_database_gets_new_nullable_columns(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'old.db').as_posix()}")
    install_connection_hooks(engine.sync_engine)
    try:
        await create_sqlite_schema(engine)
        async with engine.begin() as connection:  # an api_tokens table from before the vault
            await connection.execute(sa.text("DROP TABLE api_token_permissions"))
            await connection.execute(sa.text("DROP TABLE api_tokens"))
            await connection.execute(
                sa.text("CREATE TABLE api_tokens (id CHAR(32) PRIMARY KEY, name VARCHAR(100))")
            )
        assert await create_sqlite_schema(engine) is False
        async with engine.connect() as connection:
            names = await connection.run_sync(
                lambda c: {col["name"] for col in sa.inspect(c).get_columns("api_tokens")}
            )
        assert {"secret_key_id", "secret_nonce", "secret_ciphertext"} <= names
    finally:
        await engine.dispose()


def test_outdated_local_database_is_set_aside_and_current_ones_are_kept(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing

    from api_platform.dev.__main__ import retire_outdated_database
    from api_platform.dev.schema import SCHEMA_VERSION

    def make(path: Path, version: int) -> None:
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("CREATE TABLE t (id INTEGER)")
            connection.execute(f"PRAGMA user_version = {version}")
            connection.commit()

    old = tmp_path / "old.db"
    make(old, 0)
    retire_outdated_database(old)
    assert not old.exists() and len(list(tmp_path.glob("old.db.old-*"))) == 1

    current = tmp_path / "current.db"
    make(current, SCHEMA_VERSION)
    retire_outdated_database(current)
    assert current.exists()

    retire_outdated_database(tmp_path / "missing.db")  # nothing to do, no error
