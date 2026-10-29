"""Independent disposable data suite; reuse TLS setup without P3 fixture facts."""

import asyncio
import base64
import json
import os
import runpy
import secrets
import sys
import traceback
from collections import Counter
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
    api_tokens,
    auth_sessions,
    roles,
    security_audit_events,
    users,
)
from api_platform.infrastructure.passwords import Argon2Passwords, PasswordWorker
from api_platform.infrastructure.status_schema import data_record_states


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
            by_code = {item["code"]: item for item in all_types}
            check(set(by_code) == {"browser_dataset", "browser_matrix"}, "D02")
            check(
                all(
                    item["status"] == "active"
                    and item["revision"] == 2
                    and item["frozen_at"] is not None
                    and item["dedup_key_id"] == "data-browser-dedup"
                    for item in all_types
                ),
                "D02",
            )
            dataset, matrix = by_code["browser_dataset"], by_code["browser_matrix"]
            all_records = (await connection.execute(sa.select(data_records))).mappings().all()
            records = [item for item in all_records if item["type_id"] == dataset["id"]]
            guest = [item for item in all_records if item["type_id"] == matrix["id"]]
            check(len(records) == 2 and len(guest) == 1 and len(all_records) == 3, "D03")
            check(
                all(
                    item["owner_id"] == owner
                    and item["encryption_key_id"] == "data-browser-encryption"
                    and item["projection"] == {"region": "test"}
                    and len(item["ciphertext"]) > 16
                    and len(item["nonce"]) == 12
                    and len(item["fingerprint"]) == 32
                    for item in records
                )
                and guest[0]["owner_id"] != owner
                and guest[0]["projection"] == {"region": "test"}
                and len({item["nonce"] for item in all_records}) == 3
                and len({item["fingerprint"] for item in all_records}) == 3,
                "D04",
            )
            protector = AeadDataProtector(keys, JcsCanonicalizer())
            accounts = set()
            for item, kind in [(row, dataset) for row in records] + [(guest[0], matrix)]:
                context = PayloadContext(
                    item["id"],
                    item["type_id"],
                    item["owner_id"],
                    item["fingerprint"],
                    item["encryption_key_id"],
                    kind["dedup_key_id"],
                )
                decoded = decode_payload(
                    protector.decrypt(EncryptedPayload(item["nonce"], item["ciphertext"]), context)
                )
                check(
                    decoded
                    == {"account": decoded.get("account"), "secret": secret, "region": "test"}
                    and secret.encode() not in item["ciphertext"]
                    and protector.fingerprint(
                        decode_definition(kind["definition"]),
                        decoded,
                        item["type_id"],
                        item["owner_id"],
                        kind["dedup_key_id"],
                    )
                    == item["fingerprint"],
                    "D07",
                )
                accounts.add((kind["code"], decoded["account"]))
            check(
                accounts
                == {
                    ("browser_dataset", "first"),
                    ("browser_dataset", "second"),
                    ("browser_matrix", "a"),
                },
                "D08",
            )
            states = (
                (
                    await connection.execute(
                        sa.select(data_record_states.c.record_id, data_record_states.c.status)
                    )
                )
                .mappings()
                .all()
            )
            by_record = {item["record_id"]: item["status"] for item in states}
            check(
                sorted(by_record.get(item["id"], "unused") for item in records)
                == ["unused", "used"]
                and by_record.get(guest[0]["id"], "unused") == "unused",
                "D09",
            )
            audits = (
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
            counted = Counter(
                item["action"]
                for item in audits
                if item["action"] in {"data.type.create", "data.type.activate", "data.submit"}
            )
            check(
                counted
                == Counter({"data.type.create": 2, "data.type.activate": 2, "data.submit": 3}),
                "D05",
            )
            check(
                all(
                    item["outcome"] == "success"
                    and item["details"]
                    == {
                        "revision": 1 if item["action"] == "data.type.create" else 2,
                        "status": "draft" if item["action"] == "data.type.create" else "active",
                    }
                    and item["actor_id"] == owner
                    for item in audits
                    if item["action"].startswith("data.type.")
                ),
                "D05",
            )
            reads = [item for item in audits if item["action"] == "data.payload.read"]
            check(
                len(reads) >= 1
                and all(
                    item["actor_id"] == owner and item["target_id"] in {r["id"] for r in records}
                    for item in reads
                ),
                "D12",
            )
            sessions = (await connection.execute(sa.select(auth_sessions))).mappings().all()
            check(
                len(sessions) == 2
                and all(
                    item["user_id"] == owner
                    and item["revocation_reason"] == "logout"
                    and item["revoked_at"] is not None
                    and item["reauthenticated_at"] is not None
                    for item in sessions
                ),
                "D06",
            )
            check(
                await connection.scalar(sa.select(sa.func.count()).select_from(api_tokens)) == 0,
                "D14",
            )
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
            # Routes, claims and record states share this switch (ADR-042/047).
            API_DATA_CLAIMS_ENABLED="true",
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
