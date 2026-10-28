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
from uuid import UUID, uuid4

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
    permissions,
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
            check(
                await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 6,
                "C01",
            )
            for table in (data_publications, data_claim_requests):
                check(
                    await connection.scalar(sa.select(sa.func.count()).select_from(table)) == 0,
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
    library = runpy.run_path("/data-browser-fixture.py", run_name="fixture_library")
    asyncio.run(
        library["seed_members"](json.loads(Path("/credentials/claims-members.json").read_text()))
    )
    environment_path = Path("/auth/environment.json")
    environment = json.loads(environment_path.read_text())
    check(environment.get("API_DATA_CLAIMS_ENABLED", "false") == "false", "C02")
    environment["API_DATA_CLAIMS_ENABLED"] = "true"
    environment_path.chmod(0o600)
    environment_path.write_text(json.dumps(environment), encoding="utf-8")
    environment_path.chmod(0o400)
    print("Claims browser fixture initialized after original data SQL checks.")


async def verify(members: dict, original: dict, secret: str) -> None:
    human, machine = (UUID(members[role]["id"]) for role in ("user", "api_user"))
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
            check(len(types) == 4, "C04")
            selected = {
                row["code"]: row for row in types if row["code"].startswith("browser_claim")
            }
            check(set(selected) == {"browser_claims", "browser_claim_capacity"}, "C04")
            check(
                all(
                    row["status"] == "active" and row["revision"] == 2 for row in selected.values()
                ),
                "C04",
            )
            pubs = (await connection.execute(sa.select(data_publications))).mappings().all()
            requests = (await connection.execute(sa.select(data_claim_requests))).mappings().all()
            check(len(pubs) == 66 and all(row["status"] == "published" for row in pubs), "C05")
            records = (await connection.execute(sa.select(data_records))).mappings().all()
            check(len(records) == 73, "C06")  # Original six + three matrix + sixty-four capacity.
            matrix_type = selected["browser_claims"]["id"]
            capacity_type = selected["browser_claim_capacity"]["id"]
            added_records = [
                row for row in records if row["type_id"] in {matrix_type, capacity_type}
            ]
            check(
                len(added_records) == 67
                and all(
                    row["projection"] == {}
                    and row["encryption_key_id"] == "data-browser-encryption"
                    and len(row["nonce"]) == 12
                    and len(row["ciphertext"]) > 16
                    and secret.encode() not in row["ciphertext"]
                    for row in added_records
                ),
                "C06",
            )
            matrix_pubs = [row for row in pubs if row["type_id"] == matrix_type]
            check(sorted(row["revision"] for row in matrix_pubs) == [1, 3], "C07")
            matrix = [row for row in requests if row["requested_type_id"] == matrix_type]
            check(len(matrix) == 9, "C08")
            check(
                Counter((row["subject_id"], row["outcome"]) for row in matrix)
                == Counter(
                    {
                        (human, "allocated"): 1,
                        (machine, "allocated"): 1,
                        (machine, "no_candidate"): 7,
                    }
                ),
                "C08",
            )
            capacity = [row for row in requests if row["requested_type_id"] == capacity_type]
            check(
                96 <= len(capacity) <= 192 and all(row["subject_id"] == root for row in capacity),
                "C09",
            )
            allocated = [row for row in capacity if row["outcome"] == "allocated"]
            check(
                len(allocated) == 64 and len({row["record_id"] for row in allocated}) == 64, "C09"
            )
            check(
                len({(row["type_id"], row["distribution_fingerprint"]) for row in pubs}) == 66,
                "C10",
            )
            check(len(requests) == len(matrix) + len(capacity), "C10")
            audits = (await connection.execute(sa.select(security_audit_events))).mappings().all()
            check(
                sum(row["action"].startswith("data.") for row in audits)
                == 29 + 146 + len(requests),
                "C11",
            )
            allocated_audits = [row for row in audits if row["action"] == "data.claim.allocate"]
            check(len(allocated_audits) == len(requests), "C11")
            check(
                Counter(row["target_id"] for row in allocated_audits)
                == Counter(row["id"] for row in requests),
                "C11",
            )
            by_id = {row["id"]: row for row in requests}
            check(
                all(
                    row["actor_id"] == by_id[row["target_id"]]["subject_id"]
                    and row["details"] == {"outcome": by_id[row["target_id"]]["outcome"]}
                    for row in allocated_audits
                ),
                "C11",
            )
            raw = [row for row in audits if row["action"] == "data.claim.payload.read"]
            check(Counter(row["actor_id"] for row in raw) == Counter({human: 3, machine: 3}), "C12")
            check(
                all(
                    row["target_id"] in by_id
                    and row["actor_id"] == by_id[row["target_id"]]["subject_id"]
                    and row["details"] == {"outcome": "allocated"}
                    and row["actor_type"] == ("human" if row["actor_id"] == human else "machine")
                    for row in raw
                ),
                "C12",
            )
            pub_audits = [row for row in audits if row["action"].startswith("data.publish.")]
            check(
                len(pub_audits) == 68
                and Counter(row["action"] for row in pub_audits)
                == Counter({"data.publish.published": 67, "data.publish.withdrawn": 1}),
                "C13",
            )
            check(all(row["actor_id"] == root for row in pub_audits), "C13")
            tokens = (
                (
                    await connection.execute(
                        sa.select(api_tokens).where(api_tokens.c.user_id == machine)
                    )
                )
                .mappings()
                .all()
            )
            scopes = {
                "claim-full": {"data.claim", "data.claim.read", "data.claim.payload.read"},
                "claim-allocate": {"data.claim"},
                "claim-read": {"data.claim.read"},
                "claim-raw": {"data.claim.payload.read"},
                "claim-replacement": {"data.claim.read", "data.claim.payload.read"},
            }
            check(len(tokens) == 5 and {row["name"] for row in tokens} == set(scopes), "C14")
            for token in tokens:
                granted = set(
                    (
                        await connection.scalars(
                            sa.select(permissions.c.code)
                            .select_from(api_token_permissions.join(permissions))
                            .where(api_token_permissions.c.token_id == token["id"])
                        )
                    ).all()
                )
                check(token["revoked_at"] is not None and granted == scopes[token["name"]], "C14")
            check(
                await connection.scalar(sa.select(users.c.status).where(users.c.id == human))
                == "disabled",
                "C15",
            )
            sessions = (await connection.execute(sa.select(auth_sessions))).mappings().all()
            check(
                len(sessions) == 7 and all(row["revoked_at"] is not None for row in sessions), "C16"
            )
            check(all(row["reauthenticated_at"] is not None for row in sessions), "C16")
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
                json.loads(Path("/credentials/claims-members.json").read_text()),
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
