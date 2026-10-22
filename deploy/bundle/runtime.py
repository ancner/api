"""Explicit bundle-only environment adapter; no application or global configuration change."""

import asyncio
import json
import os
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit

FLAGS = (
    "API_DATA_ENABLED",
    "API_DATA_CLAIMS_ENABLED",
    "API_DEVICES_ENABLED",
    "API_DEVICE_PRESENCE_ENABLED",
    "API_DEVICE_TASKS_ENABLED",
)
AUTH = (
    "API_AUTH_JWT_PRIVATE_KEY",
    "API_AUTH_JWT_PUBLIC_KEYS",
    "API_AUTH_JWT_ACTIVE_KID",
    "API_AUTH_JWT_ISSUER",
    "API_AUTH_JWT_AUDIENCE",
    "API_AUTH_CSRF_KEY",
    "API_AUTH_ALLOWED_ORIGINS",
)
KEYS = (
    "API_DATA_ENCRYPTION_KEYS",
    "API_DATA_ACTIVE_ENCRYPTION_KEY_ID",
    "API_DATA_DEDUP_KEYS",
    "API_DATA_ACTIVE_DEDUP_KEY_ID",
    "API_TASK_ENCRYPTION_KEYS",
    "API_TASK_ACTIVE_ENCRYPTION_KEY_ID",
)
FIXED = {
    "API_ENVIRONMENT": "test",
    "API_AUTH_DEVELOPMENT_COOKIE_INSECURE": "false",
    "API_DB_POOL_SIZE": "5",
    "API_DB_MAX_OVERFLOW": "0",
    "API_DB_POOL_TIMEOUT_SECONDS": "5",
    "API_DB_CONNECT_TIMEOUT_SECONDS": "5",
    "API_DB_STATEMENT_TIMEOUT_MS": "10000",
    "API_DB_LOCK_TIMEOUT_MS": "3000",
    "API_REDIS_TIMEOUT_SECONDS": "3",
    "API_REDIS_MAX_CONNECTIONS": "20",
}


def require(value):
    if not value:
        raise ValueError("Bundle configuration rejected; values suppressed")


def read_private(path, owners=None):
    path = Path(path)
    require(not path.is_symlink())
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_size <= 131072)
        if os.name == "posix":
            require(
                info.st_mode & 0o077 == 0 and info.st_uid in (owners or (0, 10001, os.geteuid()))
            )
        return source.read()


def validate(values):
    require(__debug__ and isinstance(values, dict))
    expected = set(FIXED) | set(FLAGS + AUTH + KEYS) | {"API_DATABASE_URL", "API_REDIS_URL"}
    require(set(values) == expected and all(isinstance(v, str) for v in values.values()))
    require(all(values[k] == v for k, v in FIXED.items()))
    require(all(values[k] in ("true", "false") for k in FLAGS))
    require(values[FLAGS[1]] != "true" or values[FLAGS[0]] == "true")
    require(not any(values[k] == "true" for k in FLAGS[3:]) or values[FLAGS[2]] == "true")
    database = urlsplit(values["API_DATABASE_URL"])
    cache = urlsplit(values["API_REDIS_URL"])
    require(
        database.scheme == "postgresql+asyncpg"
        and database.hostname == "postgres"
        and database.username == "bundle"
        and database.password
        and database.path == "/bundle"
        and database.port == 5432
        and not database.query
        and not database.fragment
    )
    require(
        cache.scheme == "redis"
        and cache.hostname == "redis"
        and cache.username == "default"
        and cache.password
        and cache.path == "/0"
        and cache.port == 6379
        and not cache.query
        and not cache.fragment
    )


def load(path="/run/bundle/environment.json"):
    values = json.loads(read_private(path))
    validate(values)
    # Inherited container variables cannot override or extend bundle configuration.
    for key in tuple(os.environ):
        if key.startswith("API_"):
            del os.environ[key]
    os.environ.update(values)
    from api_platform.bootstrap.auth_settings import AuthSettings
    from api_platform.bootstrap.data_settings import DataSettings
    from api_platform.bootstrap.settings import Settings
    from api_platform.bootstrap.task_settings import TaskSettings

    settings = Settings()
    AuthSettings(environment=settings.environment).access_tokens()
    if values[FLAGS[0]] == "true":
        DataSettings().key_ring()
    if values[FLAGS[4]] == "true":
        TaskSettings().key_ring()
    return values


def verify_snapshot(expected, actual, initialized):
    require(expected is not None and actual == [expected] and initialized is not None)


async def database_state(session):
    import sqlalchemy as sa
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from api_platform.bootstrap.data_settings import DataSettings
    from api_platform.bootstrap.task_settings import TaskSettings
    from api_platform.infrastructure.data_keys import validate_bindings
    from api_platform.infrastructure.identity_schema import identity_guard
    from api_platform.infrastructure.task_keys import validate_task_bindings

    expected = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    actual = list(
        (await session.execute(sa.text("SELECT version_num FROM alembic_version"))).scalars()
    )
    initialized = await session.scalar(
        sa.select(identity_guard.c.bootstrapped_at).where(identity_guard.c.id == 1)
    )
    verify_snapshot(expected, actual, initialized)
    if os.environ["API_DATA_ENABLED"] == "true":
        await validate_bindings(session, DataSettings().key_ring())
    if os.environ["API_DEVICE_TASKS_ENABLED"] == "true":
        await validate_task_bindings(session, TaskSettings().key_ring())


async def dependencies(empty=False, verified=False):
    import sqlalchemy as sa

    from api_platform.bootstrap.resources import open_resources
    from api_platform.bootstrap.settings import Settings

    for attempt in range(20):
        try:
            async with open_resources(Settings()) as resources:
                async with resources.sessions() as session:
                    require(await session.scalar(sa.text("SELECT 1")) == 1)
                    if verified:
                        await database_state(session)
                    if empty:
                        require(
                            await session.scalar(
                                sa.text(
                                    "SELECT count(*) FROM pg_class c JOIN pg_namespace n "
                                    "ON n.oid=c.relnamespace WHERE n.nspname='public'"
                                )
                            )
                            == 0
                        )
                require(await resources.redis.ping())
                if empty:
                    require(await resources.redis.dbsize() == 0)
            return
        except Exception:
            if empty or verified or attempt == 19:
                raise
            await asyncio.sleep(1)


def https_probe():
    import http.client
    import socket
    import ssl

    (origin,) = json.loads(os.environ["API_AUTH_ALLOWED_ORIGINS"])
    parsed = urlsplit(origin)
    ca = Path("/run/bundle/ca.crt")
    context = ssl.create_default_context(cafile=str(ca) if ca.exists() else None)
    # Connect on the container port while verifying the configured public SNI/Host.
    # This supports a published port different from 8443 without disabling TLS checks.
    with socket.create_connection(("frontend", 8443), timeout=5) as connection:
        with context.wrap_socket(connection, server_hostname=parsed.hostname) as secure:
            client = http.client.HTTPConnection(parsed.hostname, timeout=5)
            client.sock = secure
            client.request(
                "POST",
                "/api/v1/auth/context",
                b"{}",
                {
                    "Host": parsed.netloc,
                    "Origin": origin,
                    "Content-Type": "application/json",
                    "X-CSRF-Bootstrap": "1",
                },
            )
            response = client.getresponse()
            require(response.status == 200 and response.getheader("Cache-Control") == "no-store")
            payload = json.loads(response.read(16384))
            require(isinstance(payload["data"]["csrf_token"], str))


def main(args):
    require(len(args) == 1)
    action = args[0]
    commands = {
        "serve": [
            "uvicorn",
            "api_platform.bootstrap.app:create_app",
            "--factory",
            "--host",
            "0.0.0.0",
            "--port",
            "8000",
            "--no-access-log",
            "--log-config",
            "logging.json",
        ],
        "migrate": ["python", "-m", "alembic", "upgrade", "head"],
        "bind-data": ["python", "-m", "api_platform.bootstrap.register_data_keys"],
        "bind-task": ["python", "-m", "api_platform.bootstrap.register_task_keys"],
        "admin": ["python", "-m", "api_platform.bootstrap.initialize_admin"],
    }
    require(action in set(commands) | {"ready", "empty", "verified", "https"})
    values = load()
    if action == "https":
        https_probe()
        print("Bundle trusted HTTPS and authentication context check passed.")
        return
    if action in ("ready", "empty", "verified"):
        asyncio.run(dependencies(action == "empty", action == "verified"))
        print("Bundle authenticated dependency check passed.")
        return
    if action == "bind-data":
        require(values[FLAGS[0]] == "true")
    if action == "bind-task":
        require(values[FLAGS[4]] == "true")
    os.execvp(commands[action][0], commands[action])


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (Exception, KeyboardInterrupt):
        print("Bundle operation failed; configuration values suppressed.", file=sys.stderr)
        raise SystemExit(1) from None
