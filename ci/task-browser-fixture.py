"""Append task HTTPS after B22 SQL; hash and preserve all twenty existing tables."""

import asyncio
import base64
import json
import os
import runpy
import secrets
import sys
import traceback
from collections import Counter
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from api_platform.bootstrap.register_task_keys import register
from api_platform.infrastructure.data_schema import data_key_bindings
from api_platform.infrastructure.identity_schema import (
    api_token_permissions,
    api_tokens,
    auth_sessions,
    devices,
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
    str(Path(__file__).with_name("presence-browser-fixture.py")), run_name="fixture_library"
)
TABLES = library["TABLES"]
snapshot = library["snapshot"]


def check(value, code):
    if not value:
        raise RuntimeError(code)


def prepare(write):
    write("/auth/tasks-baseline.json", "{}", owner=10001)


async def capture():
    engine = create_async_engine(os.environ["API_DATABASE_URL"], hide_parameters=True)
    try:
        async with engine.connect() as conn:
            for table in (device_tasks, device_task_payloads, device_task_pull_requests):
                check(await conn.scalar(sa.select(sa.func.count()).select_from(table)) == 0, "T01")
            check(
                await conn.scalar(sa.select(sa.func.count()).select_from(devices)) == 4,
                "T01",
            )
            return await snapshot(conn)
    finally:
        await engine.dispose()


def initialize():
    baseline = asyncio.run(capture())
    target = Path("/auth/tasks-baseline.json")
    target.chmod(0o600)
    target.write_text(json.dumps(baseline), encoding="utf-8")
    target.chmod(0o400)
    path = Path("/auth/environment.json")
    environment = json.loads(path.read_text(encoding="utf-8"))
    check(
        environment.get("API_DEVICES_ENABLED") == "true"
        and environment.get("API_DEVICE_TASKS_ENABLED", "false") == "false",
        "T02",
    )
    environment.update(
        API_DEVICE_TASKS_ENABLED="true",
        API_TASK_ENCRYPTION_KEYS=json.dumps(
            {"task-browser-key": base64.b64encode(secrets.token_bytes(32)).decode()}
        ),
        API_TASK_ACTIVE_ENCRYPTION_KEY_ID="task-browser-key",
    )
    path.chmod(0o600)
    path.write_text(json.dumps(environment), encoding="utf-8")
    path.chmod(0o400)
    os.environ.update(environment)
    asyncio.run(register())
    print("Task browser initialized after original B22 and twenty-table SQL checks.")


async def verify(original):
    engine = create_async_engine(os.environ["API_DATABASE_URL"], hide_parameters=True)
    try:
        async with engine.connect() as conn:
            current = await snapshot(conn)
            check(set(current) == set(original), "T03")
            check(
                all(
                    not (Counter(rows) - Counter(current[name])) for name, rows in original.items()
                ),
                "T03",
            )
            growing = {
                "users",
                "devices",
                "auth_sessions",
                "refresh_credentials",
                "api_tokens",
                "api_token_permissions",
                "security_audit_events",
                "data_key_bindings",
                "device_tasks",
                "device_task_payloads",
                "device_task_pull_requests",
            }
            check(all(current[n] == original[n] for n in original if n not in growing), "T04")
            check(
                await conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
                == "0012_route_states_lease",
                "T04",
            )
            check(len(current["devices"]) == len(original["devices"]) + 2, "T05")
            check(len(current["users"]) == len(original["users"]) + 2, "T05")
            ledger = (
                (
                    await conn.execute(
                        sa.select(
                            devices.c.id,
                            devices.c.code,
                            devices.c.revision,
                            users.c.auth_epoch,
                            users.c.status,
                        )
                        .join(users, users.c.id == devices.c.id)
                        .where(devices.c.code.in_(["task_device_a", "task_device_b"]))
                    )
                )
                .mappings()
                .all()
            )
            check(len(ledger) == 2, "T05")
            a = next(r for r in ledger if r["code"] == "task_device_a")
            b = next(r for r in ledger if r["code"] == "task_device_b")
            check(a["revision"] == 3 and a["auth_epoch"] == 3, "T05")
            check(b["revision"] == 1 and b["auth_epoch"] == 1, "T05")
            check(all(r["status"] == "active" for r in ledger), "T05")
            tasks = (await conn.execute(sa.select(device_tasks))).mappings().all()
            check(len(tasks) == 6, "T06")
            expected = {
                "ui_cancel": (a["id"], "cancelled", 2, None, None),
                "normal": (a["id"], "succeeded", 4, "succeeded", None),
                "late": (a["id"], "reconciled", 5, "succeeded", "stopped_unknown"),
                "epoch": (a["id"], "reconciled", 5, "failed", "confirmed_failure"),
                "unsupported": (b["id"], "failed", 3, "rejected", None),
                "peer": (b["id"], "succeeded", 4, "succeeded", None),
            }
            check({r["task_type"] for r in tasks} == set(expected), "T06")
            for row in tasks:
                check(
                    (
                        row["device_id"],
                        row["status"],
                        row["revision"],
                        row["report_outcome"],
                        row["resolution"],
                    )
                    == expected[row["task_type"]],
                    "T06",
                )
                check(row["terminal_at"] is not None, "T06")
            payloads = (await conn.execute(sa.select(device_task_payloads))).mappings().all()
            check(len(payloads) == 13, "T07")
            check(
                Counter(r["kind"] for r in payloads)
                == Counter(input=6, result=5, reconciliation=2),
                "T07",
            )
            check(len({(r["key_id"], bytes(r["nonce"])) for r in payloads}) == 13, "T07")
            check(
                all(
                    r["key_id"] == "task-browser-key" and len(r["ciphertext"]) >= 16
                    for r in payloads
                ),
                "T07",
            )
            pulls = (await conn.execute(sa.select(device_task_pull_requests))).mappings().all()
            check(len(pulls) == 8, "T08")
            check(
                Counter(r["outcome"] for r in pulls)
                == Counter(delivered=5, existing=1, review_required=1, no_task=1),
                "T08",
            )
            references = {r["id"]: r for r in tasks}
            for pull in pulls:
                if pull["outcome"] == "no_task":
                    check(pull["task_id"] is None and pull["delivery_id"] is None, "T08")
                else:
                    row = references[pull["task_id"]]
                    check(
                        row["device_id"] == pull["device_id"]
                        and row["delivery_id"] == pull["delivery_id"],
                        "T08",
                    )
            bindings = (
                (
                    await conn.execute(
                        sa.select(data_key_bindings).where(
                            data_key_bindings.c.purpose == "task_encryption"
                        )
                    )
                )
                .mappings()
                .all()
            )
            check(len(bindings) == 1 and bindings[0]["key_id"] == "task-browser-key", "T09")
            check(
                len(current["data_key_bindings"]) == len(original["data_key_bindings"]) + 1, "T09"
            )
            tokens = (await conn.execute(sa.select(api_tokens))).mappings().all()
            check(
                all(t["revoked_at"] is not None and len(t["secret_digest"]) == 32 for t in tokens),
                "T10",
            )
            check(len(current["api_tokens"]) == len(original["api_tokens"]) + 5, "T10")
            granted = (
                await conn.execute(
                    sa.select(api_tokens.c.name, permissions.c.code)
                    .join(
                        api_token_permissions, api_token_permissions.c.token_id == api_tokens.c.id
                    )
                    .join(permissions, permissions.c.id == api_token_permissions.c.permission_id)
                    .where(api_tokens.c.name.like("task_%"))
                )
            ).all()
            grouped = {}
            for name, code in granted:
                grouped.setdefault(name, set()).add(code)
            full = {"task.read", "task.payload.read", "task.pull", "task.execute"}
            check(
                grouped
                == {
                    "task_a_first": full,
                    "task_a_peer": full,
                    "task_a_new_epoch": full,
                    "task_b_full": full,
                    "task_b_read": {"task.read"},
                },
                "T10",
            )
            audits = (
                (
                    await conn.execute(
                        sa.select(security_audit_events).where(
                            security_audit_events.c.action.like("task.%")
                        )
                    )
                )
                .mappings()
                .all()
            )
            counts = Counter(r["action"] for r in audits)
            check(
                {k: v for k, v in counts.items() if k != "task.payload.read"}
                == {
                    "task.create": 6,
                    "task.deliver": 5,
                    "task.start": 4,
                    "task.report": 5,
                    "task.cancel": 1,
                    "task.reconcile": 2,
                },
                "T11",
            )
            check(counts["task.payload.read"] >= 6, "T11")
            check(all(r["target_id"] in references for r in audits), "T11")
            check(
                await conn.scalar(
                    sa.select(sa.func.count())
                    .select_from(auth_sessions)
                    .where(auth_sessions.c.revoked_at.is_(None))
                )
                == 0,
                "T12",
            )
    finally:
        await engine.dispose()
    print(
        "Task browser final SQL, permanent receipts, encrypted evidence "
        "and twenty-table old facts passed."
    )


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
            verify(json.loads(Path("/auth/tasks-baseline.json").read_text(encoding="utf-8")))
        )
    else:
        raise RuntimeError("Invalid mode")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        code = (
            str(error)
            if type(error) is RuntimeError and str(error) in {f"T{i:02}" for i in range(1, 13)}
            else "unclassified"
        )
        lines = [
            r.lineno
            for r in traceback.extract_tb(error.__traceback__)
            if Path(r.filename).name == "task-browser-fixture.py"
        ]
        print(
            f"Task browser fixture failed: {code}; line={lines[-1] if lines else 0}; "
            "sensitive details suppressed.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
