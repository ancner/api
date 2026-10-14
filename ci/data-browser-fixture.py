"""Independent disposable data suite; reuse TLS setup without P3 fixture facts."""

import asyncio
import base64
import json
import os
import runpy
import secrets
import sys
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine

from api_platform.application.data_crypto import EncryptedPayload, PayloadContext
from api_platform.bootstrap.data_settings import DataSettings
from api_platform.bootstrap.initialize_admin import initialize
from api_platform.bootstrap.register_data_keys import register
from api_platform.domain.data_definition import decode_definition
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer, decode_payload
from api_platform.infrastructure.data_schema import data_key_bindings, data_records, data_types
from api_platform.infrastructure.identity_schema import auth_sessions, security_audit_events, users


def check(condition: bool, code: str) -> None:
    if not condition:
        raise RuntimeError(code)


async def verify(secret: str) -> None:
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
            types = (await connection.execute(sa.select(data_types))).mappings().all()
            check(
                len(types) == 1
                and types[0]["status"] == "paused"
                and types[0]["revision"] == 3
                and types[0]["frozen_at"] is not None
                and types[0]["dedup_key_id"] == "data-browser-dedup",
                "D02",
            )
            records = (await connection.execute(sa.select(data_records))).mappings().all()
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
            expected = {
                "data.type.create": 1,
                "data.type.activate": 1,
                "data.type.pause": 1,
                "data.submit": 3,
                "data.payload.read": 4,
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
                len(sessions) == 1
                and sessions[0]["revocation_reason"] == "logout"
                and sessions[0]["revoked_at"] is not None
                and sessions[0]["reauthenticated_at"] is not None,
                "D06",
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
        return
    base["configure"]()
    if mode == "initialize":
        command.upgrade(Config("alembic.ini"), "head")
        admin = json.loads(Path("/credentials/admin.json").read_text())
        asyncio.run(initialize(admin["username"], "Data browser administrator", admin["password"]))
        asyncio.run(register())
    elif mode == "verify":
        secret = json.loads(Path("/credentials/data.json").read_text())["secret"]
        asyncio.run(verify(secret))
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
            and str(error) in {"D01", "D02", "D03", "D04", "D05", "D06", "D07", "D08"}
            else "unclassified"
        )
        print(
            f"Data browser fixture step failed: {code}; sensitive details suppressed.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
