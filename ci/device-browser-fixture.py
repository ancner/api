"""Append devices only after old data/claims facts have been independently verified."""

import asyncio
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

from api_platform.infrastructure.claim_schema import (
    data_claim_requests,
    data_publications,
)
from api_platform.infrastructure.data_schema import data_records, data_types
from api_platform.infrastructure.identity_schema import (
    api_token_permissions,
    api_tokens,
    auth_sessions,
    devices,
    permissions,
    role_permissions,
    roles,
    security_audit_events,
    users,
)
from api_platform.infrastructure.status_schema import data_record_states

claims = runpy.run_path(
    str(Path(__file__).with_name("claims-browser-fixture.py")),
    run_name="fixture_library",
)
TABLES = claims["BASELINE"] + (
    data_publications,
    data_claim_requests,
    devices,
    roles,
    permissions,
    role_permissions,
)


def check(value: bool, code: str) -> None:
    if not value:
        raise RuntimeError(code)


async def snapshot(connection) -> dict:
    result = {}
    for table in TABLES:
        rows = (await connection.execute(sa.select(table))).mappings().all()
        result[table.name] = sorted(claims["digest"](dict(row)) for row in rows)
    return result


def prepare(write) -> None:
    username = "device_browser_admin"
    password = secrets.token_urlsafe(36)
    while username in password.casefold() or "api" in password.casefold():
        password = secrets.token_urlsafe(36)
    write(
        "/credentials/devices-admin.json",
        json.dumps(dict(id=str(uuid4()), username=username, password=password)),
    )
    write("/auth/devices-baseline.json", "{}", owner=10001)


async def capture_baseline() -> dict:
    engine = create_async_engine(os.environ["API_DATABASE_URL"], hide_parameters=True)
    try:
        async with engine.connect() as connection:
            check(
                await connection.scalar(sa.select(sa.func.count()).select_from(devices)) == 0,
                "V01",
            )
            return await snapshot(connection)
    finally:
        await engine.dispose()


def initialize() -> None:
    original = asyncio.run(capture_baseline())
    target = Path("/auth/devices-baseline.json")
    target.chmod(0o600)
    target.write_text(json.dumps(original), encoding="utf-8")
    target.chmod(0o400)
    data = runpy.run_path(
        str(Path(__file__).with_name("data-browser-fixture.py")),
        run_name="fixture_library",
    )
    asyncio.run(
        data["seed_members"](
            {
                "admin": json.loads(
                    Path("/credentials/devices-admin.json").read_text(encoding="utf-8")
                )
            }
        )
    )
    environment_path = Path("/auth/environment.json")
    environment = json.loads(environment_path.read_text(encoding="utf-8"))
    check(environment.get("API_DEVICES_ENABLED", "false") == "false", "V02")
    check(environment.get("API_DATA_CLAIMS_ENABLED") == "true", "V02")
    environment["API_DEVICES_ENABLED"] = "true"
    environment_path.chmod(0o600)
    environment_path.write_text(json.dumps(environment), encoding="utf-8")
    environment_path.chmod(0o400)
    print("Devices browser fixture initialized after original data and claims SQL checks.")


async def verify(original: dict, secret: str) -> None:
    engine = create_async_engine(os.environ["API_DATABASE_URL"], hide_parameters=True)
    try:
        async with engine.connect() as conn:
            current = await snapshot(conn)
            check(
                set(original) == set(current)
                and all(
                    not (Counter(rows) - Counter(current[name])) for name, rows in original.items()
                ),
                "V03",
            )
            root = await conn.scalar(
                sa.select(users.c.id).where(users.c.username == "browser_admin")
            )
            ledger = (await conn.execute(sa.select(devices))).mappings().all()
            check(
                len(ledger) == 2
                and {row["code"] for row in ledger} == {"browser_device_a", "browser_device_b"},
                "V04",
            )
            ids = {row["id"] for row in ledger}
            subjects = (
                (
                    await conn.execute(
                        sa.select(users, roles.c.code.label("role_code"))
                        .join(roles, users.c.role_id == roles.c.id)
                        .where(users.c.id.in_(ids))
                    )
                )
                .mappings()
                .all()
            )
            check(
                len(subjects) == 2
                and all(
                    row["principal_type"] == "machine"
                    and row["role_code"] == "api_user"
                    and row["status"] == "active"
                    and row["password_hash"] is None
                    and row["username"] == "device_" + row["id"].hex
                    for row in subjects
                ),
                "V05",
            )
            check(all(row["created_by"] == root for row in ledger), "V05")
            type_id = await conn.scalar(
                sa.select(data_types.c.id).where(data_types.c.code == "browser_devices_data")
            )
            records = (
                (
                    await conn.execute(
                        sa.select(data_records).where(data_records.c.type_id == type_id)
                    )
                )
                .mappings()
                .all()
            )
            check(
                len(records) == 2
                and {row["owner_id"] for row in records} == ids
                and all(secret.encode() not in row["ciphertext"] for row in records),
                "V06",
            )
            published = (
                (
                    await conn.execute(
                        sa.select(data_record_states).where(data_record_states.c.type_id == type_id)
                    )
                )
                .mappings()
                .all()
            )
            requests = (
                (
                    await conn.execute(
                        sa.select(data_claim_requests).where(
                            data_claim_requests.c.requested_type_id == type_id
                        )
                    )
                )
                .mappings()
                .all()
            )
            allocated = [row for row in requests if row["outcome"] == "allocated"]
            winner = next(row["id"] for row in ledger if row["code"] == "browser_device_a")
            idle = [row for row in requests if row["outcome"] == "no_candidate"]
            # Both devices were allocated their own record (state "used"); the replacement
            # token of device A then found nothing left.
            check(
                len(published) == 2
                and all(row["status"] == "used" for row in published)
                and len(requests) == 3
                and len(allocated) == 2
                and {row["subject_id"] for row in allocated} == ids
                and len({row["record_id"] for row in allocated}) == 2
                and len(idle) == 1
                and idle[0]["subject_id"] == winner,
                "V07",
            )
            for row in ledger:
                expected = (2 if row["code"] == "browser_device_a" else 1) + (
                    2 if row["id"] == winner else 0
                )
                check(row["revision"] == expected, "V08")
            check(
                all(row["auth_epoch"] == (3 if row["id"] == winner else 1) for row in subjects),
                "V08",
            )
            actions = (
                await conn.scalars(
                    sa.select(security_audit_events.c.action).where(
                        security_audit_events.c.action.like("device.%")
                    )
                )
            ).all()
            check(
                Counter(actions)
                == Counter(
                    {
                        "device.create": 2,
                        "device.name.update": 1,
                        "device.status.update": 2,
                    }
                ),
                "V09",
            )
            tokens = (
                (await conn.execute(sa.select(api_tokens).where(api_tokens.c.user_id.in_(ids))))
                .mappings()
                .all()
            )
            check(
                len(tokens) == 3
                and all(
                    row["revoked_at"] is not None and row["created_by"] == root for row in tokens
                ),
                "V10",
            )
            scopes = {
                "profile.read",
                "data.submit",
                "data.read",
                "data.payload.read",
                "data.claim",
                "data.claim.read",
                "data.claim.payload.read",
            }
            for token in tokens:
                granted = set(
                    (
                        await conn.scalars(
                            sa.select(permissions.c.code)
                            .join(
                                api_token_permissions,
                                permissions.c.id == api_token_permissions.c.permission_id,
                            )
                            .where(api_token_permissions.c.token_id == token["id"])
                        )
                    ).all()
                )
                check(granted == scopes, "V10")
            check(len(current["users"]) == len(original["users"]) + 3, "V11")
            # The new root/admin sessions are both explicitly logged out; old rows are unchanged.
            sessions = (await conn.execute(sa.select(auth_sessions))).mappings().all()
            check(all(row["revoked_at"] is not None for row in sessions), "V12")
    finally:
        await engine.dispose()
    print("Devices browser final SQL and unchanged original data and claims facts passed.")


def main() -> None:
    base = runpy.run_path(
        str(Path(__file__).with_name("browser-fixture.py")), run_name="fixture_library"
    )
    mode = sys.argv[1]
    if mode == "prepare":
        prepare(base["write"])
        return
    base["configure"]()
    if mode == "initialize":
        initialize()
    elif mode == "verify":
        original = json.loads(Path("/auth/devices-baseline.json").read_text(encoding="utf-8"))
        secret = json.loads(Path("/credentials/data.json").read_text(encoding="utf-8"))["secret"]
        asyncio.run(verify(original, secret))
    else:
        raise RuntimeError("Invalid fixture mode")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        code = (
            str(error)
            if type(error) is RuntimeError and str(error) in {f"V{i:02}" for i in range(1, 13)}
            else "unclassified"
        )
        lines = [
            item.lineno
            for item in traceback.extract_tb(error.__traceback__)
            if Path(item.filename).name == "device-browser-fixture.py"
        ]
        print(
            f"Devices browser fixture failed: {code}; line={lines[-1] if lines else 0}; "
            "sensitive details suppressed.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
