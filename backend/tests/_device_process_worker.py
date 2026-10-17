"""Abrupt device transaction test; accepts only an existing disposable schema."""

import asyncio
import json
import os
import re
import sys
from unittest.mock import patch
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api_platform.application.devices import change_device, create_device
from api_platform.application.identity_tokens import ActorReference
from api_platform.infrastructure.devices import SqlDeviceWork


def validate_context(value):
    if not isinstance(value, dict) or set(value) != {
        "schema",
        "actor",
        "session",
        "target",
        "operation",
        "phase",
    }:
        raise ValueError("Invalid context")
    if (
        not isinstance(value["schema"], str)
        or re.fullmatch(r"test_identity_[0-9a-f]{32}", value["schema"]) is None
    ):
        raise ValueError("Invalid schema")
    if value["phase"] not in {"before_commit", "after_commit"} or value["operation"] not in {
        "create",
        "disable",
    }:
        raise ValueError("Invalid operation")
    for key in ("actor", "session", "target"):
        if not isinstance(value[key], str) or UUID(value[key]).version != 4:
            raise ValueError("Invalid identifier")
    return value


async def main():
    value = validate_context(json.loads(sys.stdin.buffer.read(4097)))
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
    original = SqlDeviceWork.commit

    async def crash(work):
        if value["phase"] == "after_commit":
            await original(work)
        print("Device crash phase: " + value["phase"], flush=True)
        os._exit(73)

    try:
        actor = ActorReference(UUID(value["actor"]), UUID(value["session"]))
        with patch.object(SqlDeviceWork, "commit", crash):
            if value["operation"] == "create":
                await create_device(
                    lambda: SqlDeviceWork(sessions),
                    actor,
                    "process_device",
                    "Process fixture",
                    "device-process",
                )
            else:
                await change_device(
                    lambda: SqlDeviceWork(sessions),
                    actor,
                    UUID(value["target"]),
                    1,
                    "disabled",
                    status=True,
                    request_id="device-process",
                )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        print("Device crash worker failed", flush=True)
        sys.exit(2)
