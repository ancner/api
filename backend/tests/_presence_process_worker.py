"""Abrupt telemetry transaction confined to an existing disposable schema."""

import asyncio
import json
import os
import re
import sys
from unittest.mock import patch
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api_platform.application.device_presence import HeartbeatActor, heartbeat
from api_platform.infrastructure.device_presence import SqlPresenceWork
from api_platform.infrastructure.token_security import CredentialTokenSecurity


async def main():
    value = json.loads(sys.stdin.buffer.read(4097))
    if not isinstance(value, dict) or set(value) != {"schema", "actor", "token", "phase"}:
        raise ValueError("Invalid context")
    if (
        not isinstance(value["schema"], str)
        or re.fullmatch(r"test_identity_[0-9a-f]{32}", value["schema"]) is None
    ):
        raise ValueError("Invalid schema")
    if value["phase"] not in {"before_commit", "after_commit"} or UUID(value["actor"]).version != 4:
        raise ValueError("Invalid context")
    security = CredentialTokenSecurity()
    actor = HeartbeatActor(UUID(value["actor"]), security.parse(value["token"]))
    engine = create_async_engine(
        os.environ["TEST_DATABASE_URL"],
        hide_parameters=True,
        connect_args={
            "server_settings": {
                "search_path": value["schema"],
                "timezone": "UTC",
                "lock_timeout": "3000",
                "statement_timeout": "10000",
            }
        },
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    original = SqlPresenceWork.commit

    async def crash(work):
        if value["phase"] == "after_commit":
            await original(work)
        print("Presence crash phase: " + value["phase"], flush=True)
        os._exit(73)

    try:
        with patch.object(SqlPresenceWork, "commit", crash):
            await heartbeat(lambda: SqlPresenceWork(sessions), security, actor)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        print("Presence crash worker failed", flush=True)
        sys.exit(2)
