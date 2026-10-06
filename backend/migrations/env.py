"""Explicit migrations only; application startup never calls this environment."""

import asyncio
import os

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import create_async_engine

from api_platform.infrastructure.identity_schema import metadata

target_metadata = metadata


def database_url() -> str:
    value = os.environ.get("API_DATABASE_URL", "")
    try:
        url = make_url(value)
        valid = url.drivername == "postgresql+asyncpg" and bool(url.host and url.database)
    except (ArgumentError, ValueError, TypeError):
        valid = False
    if not valid:
        raise RuntimeError("Set API_DATABASE_URL to the isolated PostgreSQL asyncpg URL")
    return value


def run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    engine = create_async_engine(database_url(), poolclass=pool.NullPool, hide_parameters=True)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(url=database_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    supplied_connection = context.config.attributes.get("connection")
    if supplied_connection is not None:
        run_migrations(supplied_connection)
    else:
        asyncio.run(run_online())
