"""Compose infrastructure; construct lazily and release on lifespan exit."""

import json
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from api_platform.bootstrap.settings import Settings
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_bootstrap import SqlBootstrapWork
from api_platform.infrastructure.identity_login import SqlLoginWork
from api_platform.infrastructure.identity_management import SqlManagementWork
from api_platform.infrastructure.identity_self_service import SqlSelfWork
from api_platform.infrastructure.identity_sessions import SqlSessionWork
from api_platform.infrastructure.identity_tokens import SqlTokenWork
from api_platform.infrastructure.identity_users import SqlUserWork

if TYPE_CHECKING:
    from api_platform.application.task_crypto import TaskProtector
    from api_platform.bootstrap.auth_resources import IdentityResources
    from api_platform.infrastructure.data_crypto import AeadDataProtector


@dataclass(frozen=True)
class Resources:
    sessions: async_sessionmaker[AsyncSession]
    redis: Redis
    identity: "IdentityResources | None" = None
    data: "AeadDataProtector | None" = None
    tasks: "TaskProtector | None" = None

    def unit_of_work(self) -> SqlAlchemyUnitOfWork:
        return SqlAlchemyUnitOfWork(self.sessions)

    def bootstrap_work(self) -> SqlBootstrapWork:
        return SqlBootstrapWork(self.sessions)

    def session_work(self) -> SqlSessionWork:
        return SqlSessionWork(self.sessions)

    def login_work(self) -> SqlLoginWork:
        return SqlLoginWork(self.sessions)

    def token_work(self) -> SqlTokenWork:
        return SqlTokenWork(self.sessions)

    def self_work(self) -> SqlSelfWork:
        return SqlSelfWork(self.sessions)

    def user_work(self) -> SqlUserWork:
        return SqlUserWork(self.sessions)

    def management_work(self) -> SqlManagementWork:
        return SqlManagementWork(self.sessions)


def _create_engine(settings: Settings) -> AsyncEngine:
    url = settings.database_url.get_secret_value()
    if url.startswith("sqlite+aiosqlite:"):
        # Development only (validated by Settings): see api_platform.dev.
        from api_platform.dev.sqlite_compat import install_connection_hooks

        engine = create_async_engine(
            url,
            echo=False,
            hide_parameters=True,
            connect_args={"timeout": 15},
            # Keep non-ASCII text readable in stored JSON so keyword search can match it.
            json_serializer=lambda value: json.dumps(value, ensure_ascii=False),
        )
        install_connection_hooks(engine.sync_engine)
        return engine
    return create_async_engine(
        url,
        echo=False,
        hide_parameters=True,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        connect_args={
            "timeout": settings.db_connect_timeout_seconds,
            "server_settings": {
                "statement_timeout": str(settings.db_statement_timeout_ms),
                "lock_timeout": str(settings.db_lock_timeout_ms),
                "timezone": "UTC",
            },
        },
    )


def _create_redis(settings: Settings) -> Redis:
    url = settings.redis_url.get_secret_value()
    if url.startswith("memory:"):
        from api_platform.dev.memory_redis import MemoryRedis

        return MemoryRedis()  # type: ignore[return-value]
    return Redis.from_url(
        url,
        socket_timeout=settings.redis_timeout_seconds,
        socket_connect_timeout=settings.redis_timeout_seconds,
        max_connections=settings.redis_max_connections,
        decode_responses=True,
    )


@asynccontextmanager
async def open_resources(settings: Settings) -> AsyncIterator[Resources]:
    async with AsyncExitStack() as stack:
        engine = _create_engine(settings)
        stack.push_async_callback(engine.dispose)
        redis = _create_redis(settings)
        stack.push_async_callback(redis.aclose)
        yield Resources(async_sessionmaker(engine, expire_on_commit=False), redis)
