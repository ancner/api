"""Append explicit telemetry after verified devices; preserve all previous facts."""

import asyncio
import json
import os
import runpy
import sys
import traceback
from collections import Counter
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from api_platform.infrastructure.identity_schema import (
    api_tokens,
    auth_sessions,
    device_presence,
    devices,
    identity_guard,
    permissions,
    security_audit_events,
    users,
)
from api_platform.infrastructure.task_schema import (
    device_task_payloads,
    device_task_pull_requests,
    device_tasks,
)

library = runpy.run_path(
    str(Path(__file__).with_name("device-browser-fixture.py")), run_name="fixture_library"
)
TABLES = library["TABLES"] + (
    device_presence,
    identity_guard,
    device_tasks,
    device_task_payloads,
    device_task_pull_requests,
)


def check(value, code):
    if not value:
        raise RuntimeError(code)


def prepare(write):
    write("/auth/presence-baseline.json", "{}", owner=10001)


async def snapshot(conn):
    return {
        table.name: sorted(
            library["claims"]["digest"](dict(row))
            for row in (await conn.execute(sa.select(table))).mappings()
        )
        for table in TABLES
    }


async def capture():
    engine = create_async_engine(os.environ["API_DATABASE_URL"], hide_parameters=True)
    try:
        async with engine.connect() as conn:
            check(await conn.scalar(sa.select(sa.func.count()).select_from(devices)) == 2, "P01")
            check(
                await conn.scalar(sa.select(sa.func.count()).select_from(device_presence)) == 0,
                "P01",
            )
            check(
                await conn.scalar(
                    sa.select(sa.func.count())
                    .select_from(auth_sessions)
                    .where(auth_sessions.c.revoked_at.is_(None))
                )
                == 0,
                "P01",
            )
            return await snapshot(conn)
    finally:
        await engine.dispose()


def initialize():
    baseline = asyncio.run(capture())
    target = Path("/auth/presence-baseline.json")
    target.chmod(0o600)
    target.write_text(json.dumps(baseline), encoding="utf-8")
    target.chmod(0o400)
    path = Path("/auth/environment.json")
    environment = json.loads(path.read_text(encoding="utf-8"))
    check(
        environment.get("API_DEVICES_ENABLED") == "true"
        and environment.get("API_DEVICE_PRESENCE_ENABLED", "false") == "false",
        "P02",
    )
    environment.update(
        API_DEVICE_PRESENCE_ENABLED="true",
        API_DEVICE_HEARTBEAT_INTERVAL_SECONDS="10",
        API_DEVICE_OFFLINE_AFTER_SECONDS="30",
    )
    path.chmod(0o600)
    path.write_text(json.dumps(environment), encoding="utf-8")
    path.chmod(0o400)
    print("Presence browser initialized after original device SQL checks.")


async def verify(original):
    engine = create_async_engine(os.environ["API_DATABASE_URL"], hide_parameters=True)
    try:
        async with engine.connect() as conn:
            current = await snapshot(conn)
            check(
                set(current) == set(original)
                and all(
                    not (Counter(rows) - Counter(current[name])) for name, rows in original.items()
                ),
                "P03",
            )
            check(
                await conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
                == "0012_route_states_lease",
                "P04",
            )
            check(
                len(current["devices"]) == len(original["devices"]) + 2
                and len(current["users"]) == len(original["users"]) + 2,
                "P04",
            )
            for name in (
                "roles",
                "permissions",
                "role_permissions",
                "identity_guard",
                "data_key_bindings",
                "data_types",
                "data_records",
                "data_publications",
                "data_claim_requests",
            ):
                check(current[name] == original[name], "P05")
            ledger = (
                (
                    await conn.execute(
                        sa.select(
                            devices,
                            users.c.status,
                            users.c.auth_epoch,
                            users.c.display_name,
                            users.c.updated_at.label("user_updated_at"),
                        )
                        .join(users, users.c.id == devices.c.id)
                        .where(devices.c.code.in_(["presence_device_a", "presence_device_b"]))
                    )
                )
                .mappings()
                .all()
            )
            check(len(ledger) == 2, "P06")
            a = next(row for row in ledger if row["code"] == "presence_device_a")
            b = next(row for row in ledger if row["code"] == "presence_device_b")
            check(
                a["revision"] == 4
                and a["auth_epoch"] == 3
                and a["display_name"] == "Presence renamed A"
                and a["user_updated_at"] == a["updated_at"],
                "P06",
            )
            check(
                b["revision"] == 1
                and b["auth_epoch"] == 1
                and b["user_updated_at"] == b["created_at"],
                "P06",
            )
            check(all(row["status"] == "active" for row in ledger), "P06")
            recent = (await conn.execute(sa.select(device_presence))).mappings().all()
            check(
                len(recent) == 2 and {row["device_id"] for row in recent} == {a["id"], b["id"]},
                "P07",
            )
            check(
                all(
                    row["auth_epoch"] == (3 if row["device_id"] == a["id"] else 1) for row in recent
                ),
                "P07",
            )
            check(all(row["last_heartbeat_at"] > b["created_at"] for row in recent), "P07")
            tokens = (await conn.execute(sa.select(api_tokens))).mappings().all()
            check(all(row["revoked_at"] is not None for row in tokens), "P08")
            check(len(current["api_tokens"]) == len(original["api_tokens"]) + 6, "P08")
            check(all(len(row["secret_digest"]) == 32 for row in tokens), "P08")
            granted = (
                await conn.execute(
                    sa.select(api_tokens.c.name, permissions.c.code)
                    .join(
                        library["api_token_permissions"],
                        library["api_token_permissions"].c.token_id == api_tokens.c.id,
                    )
                    .join(
                        permissions,
                        permissions.c.id == library["api_token_permissions"].c.permission_id,
                    )
                    .where(api_tokens.c.name.like("presence_%"))
                )
            ).all()
            by_name = {}
            for name, code in granted:
                by_name.setdefault(name, set()).add(code)
            check(
                by_name
                == {
                    "presence_a_first": {"device.heartbeat"},
                    "presence_a_same_epoch": {"device.heartbeat"},
                    "presence_a_new_epoch": {"device.heartbeat"},
                    "presence_b_legacy": {"profile.read", "data.read", "data.claim.read"},
                    "presence_b_heartbeat": {"device.heartbeat"},
                    "presence_unbound": {"profile.read"},
                },
                "P09",
            )
            audits = (
                await conn.execute(
                    sa.select(security_audit_events.c.action, security_audit_events.c.target_id)
                )
            ).all()
            check(not any(action == "device.heartbeat" for action, _ in audits), "P10")
            for row in ledger:
                actions = Counter(action for action, target in audits if target == row["id"])
                check(
                    actions
                    == Counter(
                        {"device.create": 1, "device.name.update": 1, "device.status.update": 2}
                        if row == a
                        else {"device.create": 1}
                    ),
                    "P10",
                )
            check(
                await conn.scalar(
                    sa.select(sa.func.count())
                    .select_from(auth_sessions)
                    .where(auth_sessions.c.revoked_at.is_(None))
                )
                == 0,
                "P11",
            )
    finally:
        await engine.dispose()
    print("Presence browser final SQL, epochs, no heartbeat audits and all original facts passed.")


def main():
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
        asyncio.run(
            verify(json.loads(Path("/auth/presence-baseline.json").read_text(encoding="utf-8")))
        )
    else:
        raise RuntimeError("Invalid mode")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        code = (
            str(error)
            if type(error) is RuntimeError and str(error) in {f"P{i:02}" for i in range(1, 12)}
            else "unclassified"
        )
        lines = [
            item.lineno
            for item in traceback.extract_tb(error.__traceback__)
            if Path(item.filename).name == "presence-browser-fixture.py"
        ]
        print(
            f"Presence browser fixture failed: {code}; line={lines[-1] if lines else 0}; "
            "sensitive details suppressed.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
