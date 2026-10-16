"""Test-only abrupt client process; restricted to the caller's disposable identity schema."""

import asyncio
import json
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api_platform.application.data_claims import ClaimService
from api_platform.application.data_types import DataActor
from api_platform.infrastructure.data_claims import SqlClaimWork, claim_work
from api_platform.infrastructure.data_json import decode_payload


def validate_context(value):
    if not isinstance(value, dict) or set(value) != {
        "schema",
        "user_id",
        "credential_id",
        "type_id",
        "request_id",
        "phase",
    }:
        raise ValueError("Invalid isolated worker context")
    if not isinstance(value["schema"], str) or not re.fullmatch(
        r"test_identity_[0-9a-f]{32}", value["schema"]
    ):
        raise ValueError("Invalid isolated worker schema")
    if value["phase"] not in {"before_commit", "after_commit"}:
        raise ValueError("Invalid crash phase")
    for name in ("user_id", "credential_id", "type_id", "request_id"):
        if not isinstance(value[name], str) or UUID(value[name]).version != 4:
            raise ValueError("Invalid isolated worker identifier")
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
    actor = DataActor(
        UUID(value["user_id"]),
        UUID(value["credential_id"]),
        access_expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    service = ClaimService(lambda: claim_work(sessions), Mock(), decode_payload)
    original = SqlClaimWork.commit

    async def crash(work):
        # Called after the real request row and real audit have been inserted.
        if value["phase"] == "after_commit":
            await original(work)
        print("Claim crash phase: " + value["phase"], flush=True)
        os._exit(73)  # Deliberately bypass Python cleanup, testing server-side connection loss.

    try:
        with patch.object(SqlClaimWork, "commit", crash):
            await service.allocate(
                actor, UUID(value["type_id"]), UUID(value["request_id"]), "process-crash"
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        # Never print driver errors, connection information, input or credential metadata.
        print("Claim crash worker failed", flush=True)
        sys.exit(2)
