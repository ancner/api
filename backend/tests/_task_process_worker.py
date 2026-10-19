"""Abrupt task commit only within the parent's fresh disposable PostgreSQL schema."""

import asyncio
import json
import os
import re
import sys
from unittest.mock import patch
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api_platform.application.device_tasks import TaskMachine, TaskService
from api_platform.infrastructure.data_json import JcsCanonicalizer
from api_platform.infrastructure.device_tasks import SqlTaskWork
from api_platform.infrastructure.task_crypto import AeadTaskProtector, TaskKeyRing
from api_platform.infrastructure.token_security import CredentialTokenSecurity


async def main():
    value = json.loads(sys.stdin.buffer.read(4097))
    if (
        not isinstance(value, dict)
        or set(value)
        != {
            "schema",
            "device",
            "token",
            "phase",
            "operation",
            "task",
            "delivery",
            "instance",
            "report",
            "pull",
        }
        or re.fullmatch(r"test_identity_[0-9a-f]{32}", value["schema"]) is None
        or value["phase"] not in {"before_commit", "after_commit"}
        or value["operation"] not in {"pull", "start", "report"}
    ):
        raise ValueError("Invalid context")
    for key in ("device", "task", "delivery", "instance", "report", "pull"):
        if UUID(value[key]).version != 4:
            raise ValueError("Invalid context")
    engine = create_async_engine(
        os.environ["TEST_DATABASE_URL"],
        hide_parameters=True,
        connect_args={
            "server_settings": {
                "search_path": value["schema"],
                "application_name": "task_protocol_" + value["schema"][-12:],
                "timezone": "UTC",
                "lock_timeout": "3000",
                "statement_timeout": "10000",
            }
        },
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    security = CredentialTokenSecurity()
    actor = TaskMachine(UUID(value["device"]), security.parse(value["token"]))
    service = TaskService(
        lambda: SqlTaskWork(factory),
        security,
        AeadTaskProtector(TaskKeyRing({"task_a": b"T" * 32}, "task_a"), JcsCanonicalizer()),
        JcsCanonicalizer(),
    )
    original = SqlTaskWork.commit

    async def crash(work):
        if value["phase"] == "after_commit":
            await original(work)
        print("Task crash phase: " + value["phase"], flush=True)
        os._exit(73)

    try:
        with patch.object(SqlTaskWork, "commit", crash):
            if value["operation"] == "pull":
                await service.pull(actor, UUID(value["pull"]), "fixture")
            elif value["operation"] == "start":
                await service.start(
                    actor,
                    UUID(value["task"]),
                    UUID(value["delivery"]),
                    UUID(value["instance"]),
                    2,
                    "fixture",
                )
            else:
                await service.report(
                    actor,
                    UUID(value["task"]),
                    UUID(value["delivery"]),
                    UUID(value["instance"]),
                    UUID(value["report"]),
                    "succeeded",
                    3,
                    {"result": "synthetic"},
                    "fixture",
                )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        print("Task crash worker failed", flush=True)
        sys.exit(2)
