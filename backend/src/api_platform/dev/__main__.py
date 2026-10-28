"""One-command local development server: SQLite + in-memory Redis, no external services.

    uv run python -m api_platform.dev            # prepare (first run) and serve on :8000
    uv run python -m api_platform.dev --reset    # delete the local database first

State lives in backend/.dev/ (git-ignored). The admin account (admin / ChangeMe-Dev-2026, or
API_DEV_ADMIN_PASSWORD) is created on first run.
Never use this in production: keys are stored in plain text and PostgreSQL is not exercised.
"""

import argparse
import asyncio
import base64
import json
import os
import secrets
from contextlib import closing
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from api_platform.dev.schema import SCHEMA_VERSION

DEV_DIR = Path(__file__).resolve().parents[3] / ".dev"
ADMIN_USERNAME = "admin"
# Local-only convenience credential (the database never leaves this machine).
ADMIN_PASSWORD = os.environ.get("API_DEV_ADMIN_PASSWORD", "ChangeMe-Dev-2026")
FRONTEND_ORIGINS = ["http://127.0.0.1:5173", "http://localhost:5173"]


def _b64(size: int) -> str:
    return base64.b64encode(secrets.token_bytes(size)).decode()


def _load_secrets() -> dict[str, object]:
    path = DEV_DIR / "secrets.json"
    if path.exists():
        saved: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
        return saved
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    values: dict[str, object] = {
        "jwt_private_key": key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode(),
        "jwt_public_key": key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode(),
        "csrf_key": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        "encryption_key": _b64(32),
        "dedup_key": _b64(32),
    }
    DEV_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(values, indent=2), encoding="utf-8")
    return values


def configure_environment(*, database: Path) -> dict[str, object]:
    values = _load_secrets()
    env = {
        "API_ENVIRONMENT": "development",
        "API_DATABASE_URL": f"sqlite+aiosqlite:///{database.as_posix()}",
        "API_REDIS_URL": "memory://local",
        "API_AUTH_JWT_PRIVATE_KEY": values["jwt_private_key"],
        "API_AUTH_JWT_PUBLIC_KEYS": json.dumps({"dev1": values["jwt_public_key"]}),
        "API_AUTH_JWT_ACTIVE_KID": "dev1",
        "API_AUTH_JWT_ISSUER": "api-dev",
        "API_AUTH_JWT_AUDIENCE": "api-dev-web",
        "API_AUTH_CSRF_KEY": values["csrf_key"],
        "API_AUTH_ALLOWED_ORIGINS": json.dumps(FRONTEND_ORIGINS),
        "API_AUTH_DEVELOPMENT_COOKIE_INSECURE": "true",
        "API_DATA_ENABLED": "true",
        "API_REAUTH_REQUIRED": "false",
        "API_DATA_CLAIMS_ENABLED": "true",
        "API_DATA_ENCRYPTION_KEYS": json.dumps({"dev1": values["encryption_key"]}),
        "API_DATA_ACTIVE_ENCRYPTION_KEY_ID": "dev1",
        "API_DATA_DEDUP_KEYS": json.dumps({"dev1": values["dedup_key"]}),
        "API_DATA_ACTIVE_DEDUP_KEY_ID": "dev1",
    }
    for name, value in env.items():
        os.environ.setdefault(name, str(value))
    return values


async def prepare() -> None:
    from sqlalchemy import func, select

    from api_platform.application.identity_bootstrap import initialize_administrator
    from api_platform.bootstrap.data_settings import DataSettings
    from api_platform.bootstrap.resources import open_resources
    from api_platform.bootstrap.settings import Settings
    from api_platform.dev.schema import create_sqlite_schema
    from api_platform.infrastructure.data_keys import register_bindings
    from api_platform.infrastructure.identity_schema import users
    from api_platform.infrastructure.passwords import Argon2Passwords, PasswordWorker

    async with open_resources(Settings()) as resources:
        engine = resources.sessions.kw["bind"]
        if await create_sqlite_schema(engine):
            print("[dev] 已创建本地 SQLite 数据库并写入角色/权限种子。")
        async with resources.sessions() as session, session.begin():
            await register_bindings(session, DataSettings().key_ring())
            count = await session.scalar(select(func.count()).select_from(users))
        if not count:
            worker = PasswordWorker()
            try:
                await initialize_administrator(
                    resources.bootstrap_work,
                    Argon2Passwords(worker),
                    username=ADMIN_USERNAME,
                    display_name="管理员",
                    password=ADMIN_PASSWORD,
                )
            finally:
                await worker.aclose()
            print(f"[dev] 已创建管理员  用户名: {ADMIN_USERNAME}  密码: {ADMIN_PASSWORD}")


def retire_outdated_database(database: Path) -> None:
    """Local data is disposable: keep an old-format database aside and start fresh."""
    import shutil
    import sqlite3
    import time

    if not database.exists():
        return
    # closing(): sqlite3's own context manager only commits, and Windows keeps the file locked.
    with closing(sqlite3.connect(database)) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        tables = connection.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
    if tables == 0 or version >= SCHEMA_VERSION:
        return
    backup = database.with_name(f"{database.name}.old-{time.strftime('%Y%m%d-%H%M%S')}")
    for suffix in ("", "-wal", "-shm"):
        source = Path(str(database) + suffix)
        if source.exists():
            shutil.move(str(source), str(backup) + suffix)
    print(f"[dev] 本地数据库格式过旧，已备份为 {backup.name} 并重新创建（开发数据可丢弃）。")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reset", action="store_true", help="delete the local database first")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    DEV_DIR.mkdir(parents=True, exist_ok=True)
    database = DEV_DIR / "dev.db"
    if args.reset:
        for suffix in ("", "-wal", "-shm"):
            Path(str(database) + suffix).unlink(missing_ok=True)
    retire_outdated_database(database)
    configure_environment(database=database)
    asyncio.run(prepare())

    import uvicorn

    print(f"[dev] 后端 http://{args.host}:{args.port}  （前端: cd frontend && npm run dev）")
    uvicorn.run(
        "api_platform.bootstrap.app:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
