"""Production deployment adapter; reuse existing application and bundle operations."""

import asyncio
import json
import os
import sys
from urllib.parse import urlsplit

sys.path.insert(0, "/opt/bundle")


def load(runtime, *, migration=False):
    values = json.loads(runtime.read_private("/run/bundle/environment.json", (10001,)))
    fixed = dict(runtime.FIXED, API_ENVIRONMENT="production")
    expected = set(fixed) | set(runtime.FLAGS + runtime.AUTH + runtime.KEYS)
    expected |= {"API_DATABASE_URL", "API_REDIS_URL"}
    runtime.require(set(values) == expected)
    runtime.require(all(isinstance(value, str) for value in values.values()))
    runtime.require(all(values[key] == value for key, value in fixed.items()))
    runtime.require(all(values[key] in ("true", "false") for key in runtime.FLAGS))
    for key, scheme, host, user, port, path in (
        ("API_DATABASE_URL", "postgresql+asyncpg", "postgres", "bundle", 5432, "/bundle"),
        ("API_REDIS_URL", "redis", "redis", "default", 6379, "/0"),
    ):
        parsed = urlsplit(values[key])
        runtime.require(
            parsed.scheme == scheme
            and parsed.hostname == host
            and parsed.username == user
            and parsed.port == port
            and parsed.path == path
            and parsed.password
            and not parsed.query
            and not parsed.fragment
        )
    for key in tuple(os.environ):
        if key.startswith("API_"):
            del os.environ[key]
    os.environ.update(values)
    from api_platform.bootstrap.auth_settings import AuthSettings
    from api_platform.bootstrap.data_settings import DataSettings
    from api_platform.bootstrap.settings import Settings
    from api_platform.bootstrap.task_settings import TaskSettings

    settings = Settings()
    auth = AuthSettings(environment=settings.environment)
    auth.access_tokens()
    auth.csrf_bytes()
    data = DataSettings()
    runtime.require(not data.claims_enabled or data.enabled)
    if data.enabled:
        data.key_ring()
    if settings.device_tasks_enabled:
        TaskSettings().key_ring()
    if migration:
        url = runtime.read_private("/run/migration/database_url", (10001,)).decode("ascii")
        parsed = urlsplit(url)
        runtime.require(
            url == url.strip()
            and not any(char in url for char in "\r\n")
            and parsed.scheme == "postgresql+asyncpg"
            and parsed.hostname == "postgres"
            and parsed.username == "api_migrator"
            and parsed.port == 5432
            and parsed.path == "/bundle"
            and parsed.password
            and not parsed.query
            and not parsed.fragment
        )
        os.environ["API_DATABASE_URL"] = url
    return values


def main(args):
    import runtime

    runtime.require(len(args) == 1)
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
    runtime.require(action in set(commands) | {"ready", "empty", "verify", "https", "snapshot"})
    values = load(runtime, migration=action == "migrate")
    if action in ("ready", "empty", "verify"):
        asyncio.run(runtime.dependencies(empty=action == "empty", verified=action == "verify"))
    elif action == "https":
        runtime.https_probe()
    elif action == "snapshot":
        print(json.dumps(asyncio.run(runtime.snapshot()), sort_keys=True))
        return
    else:
        if action in ("bind-data", "bind-task"):
            runtime.require(
                values["API_DATA_ENABLED" if action == "bind-data" else "API_DEVICE_TASKS_ENABLED"]
                == "true"
            )
        os.execvp(commands[action][0], commands[action])
    print("Production deployment operation verified; secret values suppressed.")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (Exception, KeyboardInterrupt):
        print("Production operation refused; preserve configuration and data.", file=sys.stderr)
        raise SystemExit(1) from None
