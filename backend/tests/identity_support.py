"""Shared disposable PostgreSQL identity test schema; never a supplied schema name."""

import os
import re
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def migrate(connection: Connection, target: str, *, downgrade: bool = False) -> None:
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.attributes["connection"] = connection
    if downgrade:
        command.downgrade(config, target)
    else:
        command.upgrade(config, target)


@pytest_asyncio.fixture
async def identity_engine() -> AsyncIterator[AsyncEngine]:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("No explicit isolated PostgreSQL URL; migration not run locally")
    schema = "test_identity_" + uuid4().hex
    engine = create_async_engine(
        url,
        hide_parameters=True,
        connect_args={
            "server_settings": {
                "search_path": schema,
                "timezone": "UTC",
                "lock_timeout": "3000",
                "statement_timeout": "10000",
            }
        },
    )
    created = False
    try:
        async with engine.begin() as connection:
            version = int(await connection.scalar(sa.text("SHOW server_version_num")))
            assert 170000 <= version < 180000, "Tests require PostgreSQL 17"
            await connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
            created = True
        async with engine.begin() as connection:
            await connection.run_sync(lambda sync: migrate(sync, "head"))
        yield engine
    finally:
        try:
            if created:
                assert re.fullmatch(r"test_identity_[0-9a-f]{32}", schema)
                # Only this fixture's fresh schema is removed. Never public or a supplied name.
                async with engine.begin() as connection:
                    await connection.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        finally:
            await engine.dispose()
