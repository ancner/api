"""Independent disposable data suite; reuse TLS setup without P3 fixture facts."""

import asyncio
import base64
import json
import os
import runpy
import secrets
import sys
import traceback
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine

from api_platform.application.data_crypto import EncryptedPayload, PayloadContext
from api_platform.bootstrap.data_settings import DataSettings
from api_platform.bootstrap.initialize_admin import initialize
from api_platform.bootstrap.register_data_keys import register
from api_platform.bootstrap.settings import Settings
from api_platform.domain.data_definition import decode_definition
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer, decode_payload
from api_platform.infrastructure.data_schema import data_key_bindings, data_records, data_types
from api_platform.infrastructure.identity_schema import (
    api_token_permissions,
    api_tokens,
    auth_sessions,
    permissions,
    roles,
    security_audit_events,
    users,
)
from api_platform.infrastructure.passwords import Argon2Passwords, PasswordWorker


def check(condition: bool, code: str) -> None:
    if not condition:
        raise RuntimeError(code)


async def seed_members(members: dict) -> None:
    worker = PasswordWorker()
    engine = create_async_engine(os.environ["API_DATABASE_URL"], hide_parameters=True)
    try:
        passwords = Argon2Passwords(worker)
        for role, member in members.items():
            password_hash = (
                await passwords.hash(member["password"], member["username"])
                if role != "api_user"
                else None
            )
            now = datetime.now(UTC)
            async with engine.begin() as connection:
                role_id = await connection.scalar(sa.select(roles.c.id).where(roles.c.code == role))
                await connection.execute(
                    users.insert().values(
                        id=UUID(member["id"]),
                        username=member["username"],
                        display_name=member["username"],
                        role_id=role_id,
                        principal_type="machine" if role == "api_user" else "human",
                        status="active",
                        password_hash=password_hash,
                        must_change_password=False,
                        auth_epoch=1,
                        created_at=now,
                        updated_at=now,
                    )
                )
    finally:
        await engine.dispose()
        await worker.aclose()


async def verify(secret: str, members: dict) -> None:
    keys = DataSettings().key_ring()
    engine = create_async_engine(os.environ["API_DATABASE_URL"], hide_parameters=True)
    try:
        async with engine.connect() as connection:
            owner = await connection.scalar(
                sa.select(users.c.id).where(users.c.username == "browser_admin")
            )
            bindings = (await connection.execute(sa.select(data_key_bindings))).mappings().all()
            check(
                len(bindings) == 2
                and all(
                    item["verification_digest"]
                    == keys.binding_digest(item["purpose"], item["key_id"])
                    for item in bindings
                ),
                "D01",
            )
            all_types = (await connection.execute(sa.select(data_types))).mappings().all()
            types = [item for item in all_types if item["code"] == "browser_dataset"]
            check(
                len(types) == 1
                and types[0]["status"] == "paused"
                and types[0]["revision"] == 3
                and types[0]["frozen_at"] is not None
                and types[0]["dedup_key_id"] == "data-browser-dedup",
                "D02",
            )
            all_records = (await connection.execute(sa.select(data_records))).mappings().all()
            records = [item for item in all_records if item["type_id"] == types[0]["id"]]
            check(len(records) == 3, "D03")
            check(
                all(
                    item["owner_id"] == owner
                    and item["type_id"] == types[0]["id"]
                    and item["encryption_key_id"] == "data-browser-encryption"
                    and item["projection"] == {"region": "test"}
                    and len(item["ciphertext"]) > 16
                    and len(item["nonce"]) == 12
                    and len(item["fingerprint"]) == 32
                    for item in records
                )
                and len({item["nonce"] for item in records}) == 3
                and len({item["fingerprint"] for item in records}) == 3
                and len({item["submission_id"] for item in records}) == 3,
                "D04",
            )
            protector = AeadDataProtector(keys, JcsCanonicalizer())
            policy = decode_definition(types[0]["definition"])
            accounts = set()
            for item in records:
                context = PayloadContext(
                    item["id"],
                    item["type_id"],
                    item["owner_id"],
                    item["fingerprint"],
                    item["encryption_key_id"],
                    types[0]["dedup_key_id"],
                )
                decoded = decode_payload(
                    protector.decrypt(EncryptedPayload(item["nonce"], item["ciphertext"]), context)
                )
                check(
                    decoded
                    == {"account": decoded.get("account"), "secret": secret, "region": "test"}
                    and secret.encode() not in item["ciphertext"]
                    and protector.fingerprint(
                        policy, decoded, item["type_id"], item["owner_id"], types[0]["dedup_key_id"]
                    )
                    == item["fingerprint"],
                    "D07",
                )
                accounts.add(decoded["account"])
            check(accounts == {"first", "lost", "race"}, "D08")
            all_audits = (
                (
                    await connection.execute(
                        sa.select(security_audit_events).where(
                            security_audit_events.c.action.like("data.%")
                        )
                    )
                )
                .mappings()
                .all()
            )
            first_targets = {types[0]["id"], *(item["id"] for item in records)}
            audits = [item for item in all_audits if item["target_id"] in first_targets]
            expected = {
                "data.type.create": 1,
                "data.type.activate": 1,
                "data.type.pause": 1,
                "data.submit": 3,
                "data.payload.read": 12,
            }
            check(
                {action: sum(item["action"] == action for item in audits) for action in expected}
                == expected
                and len(audits) == sum(expected.values())
                and all(
                    item["actor_id"] == owner
                    and item["outcome"] == "success"
                    and item["details"]
                    == (
                        {
                            "revision": {
                                "data.type.create": 1,
                                "data.type.activate": 2,
                                "data.type.pause": 3,
                            }[item["action"]],
                            "status": {
                                "data.type.create": "draft",
                                "data.type.activate": "active",
                                "data.type.pause": "paused",
                            }[item["action"]],
                        }
                        if item["action"].startswith("data.type.")
                        else {}
                    )
                    for item in audits
                )
                and {item["target_id"] for item in audits if item["action"] == "data.submit"}
                == {item["id"] for item in records},
                "D05",
            )
            sessions = (await connection.execute(sa.select(auth_sessions))).mappings().all()
            check(
                len(sessions) == 4
                and sum(item["user_id"] == owner for item in sessions) == 2
                and all(
                    item["revocation_reason"] == "logout"
                    and item["revoked_at"] is not None
                    and item["reauthenticated_at"] is not None
                    for item in sessions
                ),
                "D06",
            )
            matrix_types = [item for item in all_types if item["code"] == "browser_matrix"]
            check(
                len(all_types) == 2
                and len(matrix_types) == 1
                and matrix_types[0]["status"] == "active"
                and matrix_types[0]["revision"] == 2
                and matrix_types[0]["frozen_at"] is not None
                and matrix_types[0]["dedup_key_id"] == "data-browser-dedup",
                "D09",
            )
            matrix_type = matrix_types[0]
            matrix_records = [item for item in all_records if item["type_id"] == matrix_type["id"]]
            member_ids = {UUID(item["id"]) for item in members.values()}
            check(
                len(all_records) == 6
                and len(matrix_records) == 3
                and {item["owner_id"] for item in matrix_records} == member_ids
                and len({item["fingerprint"] for item in matrix_records}) == 3
                and len({item["nonce"] for item in all_records}) == 6,
                "D10",
            )
            for item in matrix_records:
                context = PayloadContext(
                    item["id"],
                    item["type_id"],
                    item["owner_id"],
                    item["fingerprint"],
                    item["encryption_key_id"],
                    matrix_type["dedup_key_id"],
                )
                decoded = decode_payload(
                    protector.decrypt(EncryptedPayload(item["nonce"], item["ciphertext"]), context)
                )
                check(
                    decoded == {"account": "matrix", "region": "test", "secret": secret}
                    and item["projection"] == {"region": "test"}
                    and protector.fingerprint(
                        decode_definition(matrix_type["definition"]),
                        decoded,
                        item["type_id"],
                        item["owner_id"],
                        matrix_type["dedup_key_id"],
                    )
                    == item["fingerprint"],
                    "D11",
                )
                record_audits = [audit for audit in all_audits if audit["target_id"] == item["id"]]
                expected_reads = [item["owner_id"]]
                if item["owner_id"] == UUID(members["admin"]["id"]):
                    expected_reads *= 3
                if item["owner_id"] == UUID(members["api_user"]["id"]):
                    expected_reads.append(owner)
                check(
                    sorted(audit["action"] for audit in record_audits)
                    == ["data.payload.read"] * len(expected_reads) + ["data.submit"]
                    and sorted(
                        audit["actor_id"]
                        for audit in record_audits
                        if audit["action"] == "data.payload.read"
                    )
                    == sorted(expected_reads)
                    and all(
                        audit["actor_id"] == item["owner_id"]
                        for audit in record_audits
                        if audit["action"] == "data.submit"
                    )
                    and all(
                        audit["outcome"] == "success" and audit["details"] == {}
                        for audit in record_audits
                    ),
                    "D12",
                )
            matrix_audits = [item for item in all_audits if item["target_id"] == matrix_type["id"]]
            check(
                len(all_audits) == 29
                and sorted(item["action"] for item in matrix_audits)
                == ["data.type.activate", "data.type.create"]
                and all(
                    item["actor_id"] == owner
                    and item["outcome"] == "success"
                    and item["details"]
                    == {
                        "revision": 1 if item["action"] == "data.type.create" else 2,
                        "status": "draft" if item["action"] == "data.type.create" else "active",
                    }
                    for item in matrix_audits
                ),
                "D13",
            )
            tokens = (await connection.execute(sa.select(api_tokens))).mappings().all()
            check(
                len(tokens) == 2
                and {item["name"] for item in tokens} == {"data-matrix-full", "data-matrix-read"}
                and all(
                    item["user_id"] == UUID(members["api_user"]["id"])
                    and item["created_by"] == owner
                    and item["revoked_at"] is not None
                    and len(item["secret_digest"]) == 32
                    for item in tokens
                ),
                "D14",
            )
            for item in tokens:
                scopes = set(
                    (
                        await connection.execute(
                            sa.select(permissions.c.code)
                            .select_from(api_token_permissions.join(permissions))
                            .where(api_token_permissions.c.token_id == item["id"])
                        )
                    ).scalars()
                )
                check(
                    scopes
                    == (
                        {"data.type.read", "data.submit", "data.read", "data.payload.read"}
                        if item["name"] == "data-matrix-full"
                        else {"data.read"}
                    ),
                    "D15",
                )
            final_admin_role = await connection.scalar(
                sa.select(roles.c.code)
                .select_from(users.join(roles, users.c.role_id == roles.c.id))
                .where(users.c.id == UUID(members["admin"]["id"]))
            )
            check(final_admin_role == "user", "D16")
    finally:
        await engine.dispose()
    print("Data browser final SQL checks passed.")


def main() -> None:
    base = runpy.run_path("/browser-fixture.py", run_name="fixture_library")
    mode = sys.argv[1]
    if mode == "prepare":
        base["prepare"]()
        environment = json.loads(Path("/auth/environment.json").read_text())
        environment.update(
            API_DATA_ENABLED="true",
            API_DATA_ENCRYPTION_KEYS=json.dumps(
                {"data-browser-encryption": base64.b64encode(secrets.token_bytes(32)).decode()}
            ),
            API_DATA_ACTIVE_ENCRYPTION_KEY_ID="data-browser-encryption",
            API_DATA_DEDUP_KEYS=json.dumps(
                {"data-browser-dedup": base64.b64encode(secrets.token_bytes(32)).decode()}
            ),
            API_DATA_ACTIVE_DEDUP_KEY_ID="data-browser-dedup",
        )
        base["write"]("/auth/environment.json", json.dumps(environment), owner=10001)
        base["write"]("/credentials/data.json", json.dumps({"secret": secrets.token_urlsafe(32)}))
        members = {}
        for role in ("user", "admin", "api_user"):
            password = secrets.token_urlsafe(36)
            while "api" in password.casefold():
                password = secrets.token_urlsafe(36)
            members[role] = {"id": str(uuid4()), "username": f"data_{role}", "password": password}
        base["write"]("/credentials/data-members.json", json.dumps(members))
        claims = runpy.run_path("/claims-browser-fixture.py", run_name="fixture_library")
        claims["prepare"](base["write"])
        devices = runpy.run_path("/device-browser-fixture.py", run_name="fixture_library")
        devices["prepare"](base["write"])
        presence = runpy.run_path("/presence-browser-fixture.py", run_name="fixture_library")
        presence["prepare"](base["write"])
        tasks = runpy.run_path("/task-browser-fixture.py", run_name="fixture_library")
        tasks["prepare"](base["write"])
        return
    base["configure"]()
    if mode == "initialize":
        print("Data browser fixture step: migrate", flush=True)
        command.upgrade(Config("alembic.ini"), "head")
        admin = json.loads(Path("/credentials/admin.json").read_text())
        print("Data browser fixture step: administrator", flush=True)
        asyncio.run(initialize(admin["username"], "Data browser administrator", admin["password"]))
        print("Data browser fixture step: register-bindings", flush=True)
        asyncio.run(register())
        print("Data browser fixture step: seed-members", flush=True)
        asyncio.run(seed_members(json.loads(Path("/credentials/data-members.json").read_text())))
        print("Data browser fixture step: initialized", flush=True)
        settings = Settings()
        print(
            json.dumps(
                {
                    "data_measurement_environment": {
                        "python": ".".join(str(value) for value in sys.version_info[:3]),
                        "db_pool_size": settings.db_pool_size,
                        "db_max_overflow": settings.db_max_overflow,
                        "db_pool_timeout_seconds": settings.db_pool_timeout_seconds,
                        "db_statement_timeout_ms": settings.db_statement_timeout_ms,
                        "db_lock_timeout_ms": settings.db_lock_timeout_ms,
                    }
                }
            ),
            flush=True,
        )
    elif mode == "verify":
        secret = json.loads(Path("/credentials/data.json").read_text())["secret"]
        members = json.loads(Path("/credentials/data-members.json").read_text())
        asyncio.run(verify(secret, members))
    else:
        raise RuntimeError("Invalid fixture mode")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Never print SQL parameters, values, keys, payloads, or raw exception text.
        code = (
            str(error)
            if type(error) is RuntimeError
            and str(error) in {f"D{number:02}" for number in range(1, 17)}
            else "unclassified"
        )
        locations = [
            entry.lineno
            for entry in traceback.extract_tb(error.__traceback__)
            if Path(entry.filename).name == "data-browser-fixture.py"
        ]
        kind = type(error).__name__
        if kind not in {
            "TypeError",
            "IntegrityError",
            "InvalidPassword",
            "OperationalError",
            "ValueError",
        }:
            kind = "unclassified"
        print(
            f"Data browser fixture step failed: {code}; kind={kind}; "
            f"line={locations[-1] if locations else 0}; sensitive details suppressed.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
