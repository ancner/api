"""Opt-in read-only probes. No table creation, flush, or migration execution."""

import os

import pytest
from sqlalchemy import text

from api_platform.bootstrap.resources import open_resources
from api_platform.bootstrap.settings import Settings


@pytest.mark.integration
async def test_isolated_postgresql_transaction_lifecycle() -> None:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not supplied; no authenticated database verification")
    settings = Settings(database_url=url, redis_url="redis://localhost/0")
    async with open_resources(settings) as resources:
        async with resources.unit_of_work() as work:
            assert await work.session.scalar(text("SELECT 1")) == 1
            version = await work.session.scalar(text("SHOW server_version_num"))
            assert version is not None
            assert 170000 <= int(version) < 180000, "Acceptance requires PostgreSQL 17"
        async with resources.unit_of_work() as work:
            assert await work.session.scalar(text("SELECT 1")) == 1
            await work.commit()


@pytest.mark.integration
async def test_isolated_redis_connection() -> None:
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.skip("TEST_REDIS_URL not supplied; Redis verification not performed")
    settings = Settings(database_url="postgresql+asyncpg://test@localhost/test", redis_url=url)
    async with open_resources(settings) as resources:
        assert await resources.redis.ping()
