"""Append claims to the already verified disposable data job; no raw diagnostics."""

import asyncio
import hashlib
import json
import os
import runpy
import secrets
import sys
import traceback
from collections import Counter
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from api_platform.infrastructure.claim_schema import data_claim_requests, data_publications
from api_platform.infrastructure.data_schema import (
    data_key_bindings,
    data_records,
    data_routes,
    data_types,
)
from api_platform.infrastructure.identity_schema import (
    api_token_permissions,
    api_tokens,
    auth_sessions,
    refresh_credentials,
    security_audit_events,
    users,
)

BASELINE = (
    data_key_bindings,
    data_routes,
    data_types,
    data_records,
    users,
    auth_sessions,
    refresh_credentials,
    api_tokens,
    api_token_permissions,
    security_audit_events,
)


def check(value: bool, code: str) -> None:
    if not value:
        raise RuntimeError(code)


def digest(row: dict) -> str:
    # Include every field, but persist only hashes in the private fixture volume.
    return hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()


async def snapshot(connection) -> dict:
    result = {}
    for table in BASELINE:
        rows = (await connection.execute(sa.select(table))).mappings().all()
        result[table.name] = sorted(digest(dict(row)) for row in rows)
    return result


def prepare(write) -> None:
    members = {}
    for role, name in (("user", "claim_member"), ("api_user", "claim_machine")):
        password = secrets.token_urlsafe(36)
        while name in password.casefold() or "api" in password.casefold():
            password = secrets.token_urlsafe(36)
        members[role] = {"id": str(uuid4()), "username": name, "password": password}
    write("/credentials/claims-members.json", json.dumps(members))
    write("/auth/claims-baseline.json", "{}", owner=10001)


async def capture_baseline() -> dict:
    engine = create_async_engine(os.environ["API_DATABASE_URL"], hide_parameters=True)
    try:
        async with engine.connect() as connection:
            # Data suite leftovers: two models' three records, each with its record state.
            check(
                await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 3,
                "C01",
            )
            check(
                await connection.scalar(sa.select(sa.func.count()).select_from(data_publications))
                == 3,
                "C01",
            )
            check(
                await connection.scalar(sa.select(sa.func.count()).select_from(data_claim_requests))
                == 0,
                "C01",
            )
            return await snapshot(connection)
    finally:
        await engine.dispose()


def initialize() -> None:
    baseline = asyncio.run(capture_baseline())
    target = Path("/auth/claims-baseline.json")
    target.chmod(0o600)
    target.write_text(json.dumps(baseline), encoding="utf-8")
    target.chmod(0o400)
    environment_path = Path("/auth/environment.json")
    environment = json.loads(environment_path.read_text())
    check(environment.get("API_DATA_CLAIMS_ENABLED", "false") == "false", "C02")
    environment["API_DATA_CLAIMS_ENABLED"] = "true"
    environment_path.chmod(0o600)
    environment_path.write_text(json.dumps(environment), encoding="utf-8")
    environment_path.chmod(0o400)
    print("Claims browser fixture initialized after original data SQL checks.")


async def verify(original: dict, secret: str) -> None:
    engine = create_async_engine(os.environ["API_DATABASE_URL"], hide_parameters=True)
    try:
        async with engine.connect() as connection:
            current = await snapshot(connection)
            check(set(original) == {table.name for table in BASELINE}, "C03")
            check(
                all(
                    not (Counter(rows) - Counter(current[name])) for name, rows in original.items()
                ),
                "C03",
            )
            root = await connection.scalar(
                sa.select(users.c.id).where(users.c.username == "browser_admin")
            )
            types = (await connection.execute(sa.select(data_types))).mappings().all()
            check(len(types) == 3, "C04")
            claimed = [row for row in types if row["code"] == "browser_claims"]
            check(
                len(claimed) == 1
                and claimed[0]["status"] == "active"
                and claimed[0]["revision"] == 2,
                "C04",
            )
            type_id = claimed[0]["id"]
            records = (await connection.execute(sa.select(data_records))).mappings().all()
            check(len(records) == 6, "C06")  # Data suite's three plus the three claimed below.
            added = [row for row in records if row["type_id"] == type_id]
            check(
                len(added) == 3
                and all(
                    row["projection"] == {"region": "test"}
                    and row["encryption_key_id"] == "data-browser-encryption"
                    and len(row["nonce"]) == 12
                    and len(row["ciphertext"]) > 16
                    and secret.encode() not in row["ciphertext"]
                    for row in added
                ),
                "C06",
            )
            order = {row["id"]: row["seq"] for row in added}
            states = (
                (
                    await connection.execute(
                        sa.select(data_publications).where(data_publications.c.type_id == type_id)
                    )
                )
                .mappings()
                .all()
            )
            # Record 1 reported succeeded, record 2 released then claimed again, record 3 untouched.
            check(
                {order[row["record_id"]]: row["status"] for row in states}
                == {1: "succeeded", 2: "used", 3: "unused"},
                "C05",
            )
            requests = (
                (
                    await connection.execute(
                        sa.select(data_claim_requests).where(
                            data_claim_requests.c.requested_type_id == type_id
                        )
                    )
                )
                .mappings()
                .all()
            )
            check(
                len(requests) == 3
                and all(
                    row["outcome"] == "allocated" and row["subject_id"] == root for row in requests
                )
                and Counter(order[row["record_id"]] for row in requests) == Counter({1: 1, 2: 2}),
                "C08",
            )
            check(
                await connection.scalar(sa.select(sa.func.count()).select_from(data_claim_requests))
                == 3,
                "C10",
            )
            audits = (await connection.execute(sa.select(security_audit_events))).mappings().all()
            allocated = [row for row in audits if row["action"] == "data.claim.allocate"]
            by_id = {row["id"]: row for row in requests}
            check(
                len(allocated) == 3
                and Counter(row["target_id"] for row in allocated) == Counter(by_id)
                and all(
                    row["actor_id"] == root and row["details"] == {"outcome": "allocated"}
                    for row in allocated
                ),
                "C11",
            )
            raw = [row for row in audits if row["action"] == "data.claim.payload.read"]
            check(
                len(raw) == 3
                and all(
                    row["actor_id"] == root
                    and row["target_id"] in by_id
                    and row["details"] == {"outcome": "allocated"}
                    for row in raw
                ),
                "C12",
            )
            sessions = (await connection.execute(sa.select(auth_sessions))).mappings().all()
            check(
                len(sessions) == 3
                and all(
                    row["user_id"] == root
                    and row["revoked_at"] is not None
                    and row["reauthenticated_at"] is not None
                    for row in sessions
                ),
                "C16",
            )
    finally:
        await engine.dispose()
    print("Claims browser final SQL and unchanged original data facts passed.")


def main() -> None:
    mode = sys.argv[1]
    base = runpy.run_path("/browser-fixture.py", run_name="fixture_library")
    if mode == "prepare":
        prepare(base["write"])
        return
    base["configure"]()
    if mode == "initialize":
        initialize()
    elif mode == "verify":
        asyncio.run(
            verify(
                json.loads(Path("/auth/claims-baseline.json").read_text()),
                json.loads(Path("/credentials/data.json").read_text())["secret"],
            )
        )
    else:
        raise RuntimeError("Invalid fixture mode")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        code = (
            str(error)
            if type(error) is RuntimeError and str(error) in {f"C{i:02}" for i in range(1, 17)}
            else "unclassified"
        )
        lines = [
            item.lineno
            for item in traceback.extract_tb(error.__traceback__)
            if Path(item.filename).name == "claims-browser-fixture.py"
        ]
        print(
            f"Claims browser fixture failed: {code}; line={lines[-1] if lines else 0}; "
            "sensitive details suppressed.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
