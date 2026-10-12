"""Disposable browser-job setup; never emits secrets or raw exceptions."""

import asyncio
import base64
import json
import os
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from sqlalchemy.ext.asyncio import create_async_engine

from api_platform.bootstrap.initialize_admin import initialize
from api_platform.infrastructure.identity_schema import (
    api_token_permissions,
    api_tokens,
    auth_sessions,
    permissions,
    refresh_credentials,
    roles,
    security_audit_events,
    users,
)


class VerificationFailure(RuntimeError):
    """Only verification checks may produce a fixed public diagnostic identifier."""


def write(path: str, value: str, *, owner: int | None = None) -> None:
    target = Path(path)
    target.write_text(value, encoding="utf-8")
    target.chmod(0o444 if owner is None else 0o400)
    if owner is not None:
        os.chown(target, owner, owner)


def prepare() -> None:
    if Path("/auth/environment.json").exists():
        raise RuntimeError("Refuse to reuse a fixture")
    password = secrets.token_urlsafe(36)
    signing = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = serialization.Encoding.PEM
    private_format = serialization.PrivateFormat.PKCS8
    encryption = serialization.NoEncryption()
    public = signing.public_key().public_bytes(pem, serialization.PublicFormat.SubjectPublicKeyInfo)
    environment = {
        "API_ENVIRONMENT": "test",
        "API_DATABASE_URL": f"postgresql+asyncpg://browser_job:{password}@postgres/browser_job",
        "API_REDIS_URL": "redis://redis:6379/15",
        "API_AUTH_JWT_PRIVATE_KEY": signing.private_bytes(pem, private_format, encryption).decode(),
        "API_AUTH_JWT_PUBLIC_KEYS": json.dumps({"browser-job": public.decode()}),
        "API_AUTH_JWT_ACTIVE_KID": "browser-job",
        "API_AUTH_JWT_ISSUER": "browser-job",
        "API_AUTH_JWT_AUDIENCE": "browser-job",
        "API_AUTH_CSRF_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        "API_AUTH_ALLOWED_ORIGINS": '["https://api.test:8443"]',
        "API_AUTH_DEVELOPMENT_COOKIE_INSECURE": "false",
    }
    write("/auth/environment.json", json.dumps(environment), owner=10001)
    write("/pg/password", password)
    admin_password = secrets.token_urlsafe(36)
    while "api" in admin_password.casefold():
        admin_password = secrets.token_urlsafe(36)
    write(
        "/credentials/admin.json",
        json.dumps({"username": "browser_admin", "password": admin_password}),
    )
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Disposable browser job CA")])
    now = datetime.now(UTC)
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    certificate = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "api.test")]))
        .issuer_name(ca_name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("api.test"), x509.DNSName("other.test")]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    write("/ca/browser-job.crt", ca.public_bytes(pem).decode())
    write("/tls/server.crt", certificate.public_bytes(pem).decode())
    write(
        "/tls/server.key",
        server_key.private_bytes(pem, private_format, encryption).decode(),
    )
    # CA private key stays in process memory, never persisted.


def configure() -> None:
    os.environ.update(json.loads(Path("/auth/environment.json").read_text()))
    if os.environ["API_DATABASE_URL"].split("@", 1)[-1] != "postgres/browser_job":
        raise RuntimeError("Refuse non-job database")


async def verify() -> None:
    engine = create_async_engine(os.environ["API_DATABASE_URL"], hide_parameters=True)
    try:
        async with engine.connect() as connection:
            user = await connection.scalar(
                sa.select(users.c.id).where(users.c.username == "browser_admin")
            )
            sessions = (
                (
                    await connection.execute(
                        sa.select(auth_sessions).where(auth_sessions.c.user_id == user)
                    )
                )
                .mappings()
                .all()
            )
            if len(sessions) != 29 or any(item["revoked_at"] is None for item in sessions):
                raise VerificationFailure("Expected twenty-nine revoked administrator sessions")
            consumed = await connection.scalar(
                sa.select(sa.func.count())
                .select_from(refresh_credentials)
                .where(
                    refresh_credentials.c.session_id.in_([item["id"] for item in sessions]),
                    refresh_credentials.c.consumed_at.is_not(None),
                )
            )
            if consumed != 19:
                raise VerificationFailure("Expected nineteen consumed refresh credentials")
            replay_sessions = [
                item for item in sessions if item["revocation_reason"] == "refresh_replay"
            ]
            if len(replay_sessions) != 1:
                raise VerificationFailure("Cross-tab replay did not revoke exactly one session")
            replay = replay_sessions[0]
            replay_refresh = (
                (
                    await connection.execute(
                        sa.select(refresh_credentials).where(
                            refresh_credentials.c.session_id == replay["id"]
                        )
                    )
                )
                .mappings()
                .all()
            )
            if (
                len(replay_refresh) != 4
                or sum(item["consumed_at"] is not None for item in replay_refresh) != 3
                or replay["last_refreshed_at"] <= replay["created_at"]
            ):
                raise VerificationFailure("Cross-tab refresh count mismatch")
            replay_events = (
                (
                    await connection.execute(
                        sa.select(security_audit_events.c.action).where(
                            security_audit_events.c.target_id == replay["id"],
                            security_audit_events.c.outcome == "success",
                        )
                    )
                )
                .scalars()
                .all()
            )
            if sorted(replay_events) != [
                "session.login",
                "session.refresh",
                "session.refresh",
                "session.refresh",
                "session.refresh_replay",
            ]:
                raise VerificationFailure("Cross-tab replay audit mismatch")
            lost_rotations = [
                item
                for item in sessions
                if item["last_refreshed_at"] > item["created_at"]
                and item["revocation_reason"] == "logout"
                and item["reauthenticated_at"] is None
            ]
            if len(lost_rotations) != 6:
                raise VerificationFailure("Lost refresh session count mismatch")
            # Five single rotations and one nine-route recovery end in logout.
            rotation_sizes: list[int] = []
            for item in lost_rotations:
                credentials = (
                    (
                        await connection.execute(
                            sa.select(refresh_credentials).where(
                                refresh_credentials.c.session_id == item["id"]
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                if (
                    len(credentials) not in (2, 10)
                    or sum(value["consumed_at"] is not None for value in credentials)
                    != len(credentials) - 1
                ):
                    raise VerificationFailure("Lost refresh credential mismatch")
                rotation_sizes.append(len(credentials))
                events = (
                    (
                        await connection.execute(
                            sa.select(security_audit_events.c.action).where(
                                security_audit_events.c.target_id == item["id"],
                                security_audit_events.c.outcome == "success",
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                if sorted(events) != ["session.login", "session.logout"] + ["session.refresh"] * (
                    len(credentials) - 1
                ):
                    raise VerificationFailure("Lost refresh audit mismatch")
            if sorted(rotation_sizes) != [2, 2, 2, 2, 2, 10]:
                raise VerificationFailure("Lost refresh credential mismatch")
            whole = [
                item
                for item in sessions
                if item["revocation_reason"] == "self_revoke"
                and item["last_refreshed_at"] > item["created_at"]
            ]
            if len(whole) != 1:
                raise VerificationFailure("Whole response session mismatch")
            whole_refresh = (
                (
                    await connection.execute(
                        sa.select(refresh_credentials).where(
                            refresh_credentials.c.session_id == whole[0]["id"]
                        )
                    )
                )
                .mappings()
                .all()
            )
            if (
                len(whole_refresh) != 2
                or sum(v["consumed_at"] is not None for v in whole_refresh) != 1
            ):
                raise VerificationFailure("Whole response credential mismatch")
            whole_events = (
                (
                    await connection.execute(
                        sa.select(security_audit_events.c.action).where(
                            security_audit_events.c.target_id == whole[0]["id"],
                            security_audit_events.c.outcome == "success",
                        )
                    )
                )
                .scalars()
                .all()
            )
            if sorted(whole_events) != ["session.login", "session.refresh", "session.revoke"]:
                raise VerificationFailure("Whole response audit mismatch")
            for plain in sessions:
                if (
                    plain["last_refreshed_at"] != plain["created_at"]
                    or plain["reauthenticated_at"] is not None
                ):
                    continue
                credentials = (
                    (
                        await connection.execute(
                            sa.select(refresh_credentials).where(
                                refresh_credentials.c.session_id == plain["id"]
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                if (
                    plain["revocation_reason"] != "logout"
                    or len(credentials) != 1
                    or credentials[0]["consumed_at"] is not None
                ):
                    raise VerificationFailure("Plain logout credential mismatch")
                events = (
                    (
                        await connection.execute(
                            sa.select(security_audit_events.c.action).where(
                                security_audit_events.c.target_id == plain["id"],
                                security_audit_events.c.outcome == "success",
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                if plain["revocation_reason"] != "logout":
                    raise VerificationFailure("Plain logout credential mismatch")
                if sorted(events) != [
                    "session.login",
                    "session.logout",
                ]:
                    raise VerificationFailure("Plain logout audit mismatch")
            security_session = max(sessions, key=lambda item: item["created_at"])
            if (
                security_session["revocation_reason"] != "logout"
                or security_session["reauthenticated_at"] is not None
                or security_session["last_refreshed_at"] != security_session["created_at"]
            ):
                raise VerificationFailure("Rejected security operation changed session")
            security_refresh = (
                (
                    await connection.execute(
                        sa.select(refresh_credentials).where(
                            refresh_credentials.c.session_id == security_session["id"]
                        )
                    )
                )
                .mappings()
                .all()
            )
            if len(security_refresh) != 1 or security_refresh[0]["consumed_at"] is not None:
                raise VerificationFailure("Rejected refresh consumed or issued credential")
            security_events = (
                (
                    await connection.execute(
                        sa.select(security_audit_events.c.action).where(
                            security_audit_events.c.target_id == security_session["id"],
                            security_audit_events.c.outcome == "success",
                        )
                    )
                )
                .scalars()
                .all()
            )
            if sorted(security_events) != ["session.login", "session.logout"]:
                raise VerificationFailure("Rejected security operation wrote success audit")
            fault_tokens = (
                (
                    await connection.execute(
                        sa.select(api_tokens).where(api_tokens.c.user_id == user)
                    )
                )
                .mappings()
                .all()
            )
            if (
                len(fault_tokens) != 5
                or {item["name"] for item in fault_tokens}
                != {
                    "browser-lost-token",
                    "browser-nonjson-token",
                    "browser-incomplete-token",
                    "browser-replacement-token",
                    "browser-late-write-committed",
                }
                or any(
                    item["created_by"] != user
                    or item["revoked_at"] is None
                    or len(item["secret_digest"]) != 32
                    or item["expires_at"] - item["created_at"] != timedelta(days=1)
                    for item in fault_tokens
                )
            ):
                raise VerificationFailure("Fault Token lifecycle mismatch")
            for item in fault_tokens:
                fault_scopes = (
                    (
                        await connection.execute(
                            sa.select(permissions.c.code)
                            .join(
                                api_token_permissions,
                                permissions.c.id == api_token_permissions.c.permission_id,
                            )
                            .where(api_token_permissions.c.token_id == item["id"])
                        )
                    )
                    .scalars()
                    .all()
                )
                if fault_scopes != ["profile.read"]:
                    raise VerificationFailure("Fault Token scope mismatch")
                for action in ["token.issue", "token.revoke"]:
                    count = await connection.scalar(
                        sa.select(sa.func.count())
                        .select_from(security_audit_events)
                        .where(
                            security_audit_events.c.actor_id == user,
                            security_audit_events.c.target_id == item["id"],
                            security_audit_events.c.action == action,
                            security_audit_events.c.outcome == "success",
                        )
                    )
                    if count != 1:
                        raise VerificationFailure("Fault Token audit mismatch")
            reduced = (
                (
                    await connection.execute(
                        sa.select(users, roles.c.code.label("role_code"))
                        .join(roles, users.c.role_id == roles.c.id)
                        .where(users.c.username == "browser_reduced")
                    )
                )
                .mappings()
                .one()
            )
            reduced_sessions = (
                (
                    await connection.execute(
                        sa.select(auth_sessions).where(auth_sessions.c.user_id == reduced["id"])
                    )
                )
                .mappings()
                .all()
            )
            if (
                reduced["role_code"] != "user"
                or reduced["principal_type"] != "human"
                or reduced["status"] != "active"
                or reduced["auth_epoch"] != 2
                or reduced["must_change_password"]
                or reduced["password_expires_at"] is not None
                or not reduced["password_hash"].startswith("$argon2id$")
                or len(reduced_sessions) != 2
                or any(item["revoked_at"] is None for item in reduced_sessions)
                or sorted(item["revocation_reason"] for item in reduced_sessions)
                != ["logout", "password_change"]
            ):
                raise VerificationFailure("Live role reduction state mismatch")
            reduced_refresh = (
                (
                    await connection.execute(
                        sa.select(refresh_credentials).where(
                            refresh_credentials.c.session_id.in_(
                                [item["id"] for item in reduced_sessions]
                            )
                        )
                    )
                )
                .mappings()
                .all()
            )
            if (
                len(reduced_refresh) != 3
                or sum(item["consumed_at"] is not None for item in reduced_refresh) != 1
            ):
                raise VerificationFailure("Live role reduction refresh mismatch")
            for action in ["user.create", "user.role.update"]:
                count = await connection.scalar(
                    sa.select(sa.func.count())
                    .select_from(security_audit_events)
                    .where(
                        security_audit_events.c.actor_id == user,
                        security_audit_events.c.target_id == reduced["id"],
                        security_audit_events.c.action == action,
                        security_audit_events.c.outcome == "success",
                    )
                )
                if count != 1:
                    raise VerificationFailure("Live role reduction audit mismatch")
            blocked_reduced = await connection.scalar(
                sa.select(sa.func.count())
                .select_from(users)
                .where(users.c.username == "reduced_denied")
            )
            reduced_creations = await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(
                    security_audit_events.c.actor_id == reduced["id"],
                    security_audit_events.c.action == "user.create",
                    security_audit_events.c.outcome == "success",
                )
            )
            if blocked_reduced != 0 or reduced_creations != 0:
                raise VerificationFailure("Reduced role forbidden creation persisted")
            changed = (
                (
                    await connection.execute(
                        sa.select(users, roles.c.code.label("role_code"))
                        .join(roles, users.c.role_id == roles.c.id)
                        .where(users.c.username == "browser_changed")
                    )
                )
                .mappings()
                .one()
            )
            if (
                changed["role_code"] != "user"
                or changed["principal_type"] != "human"
                or changed["status"] != "active"
                or changed["auth_epoch"] != 4
                or changed["must_change_password"]
                or changed["password_expires_at"] is not None
                or not changed["password_hash"].startswith("$argon2id$")
            ):
                raise VerificationFailure("Remote authority lifecycle mismatch")
            changed_sessions = (
                (
                    await connection.execute(
                        sa.select(auth_sessions).where(auth_sessions.c.user_id == changed["id"])
                    )
                )
                .mappings()
                .all()
            )
            if (
                len(changed_sessions) != 3
                or any(item["revoked_at"] is None for item in changed_sessions)
                or sorted(item["revocation_reason"] for item in changed_sessions)
                != ["logout", "password_change", "user.status.update"]
            ):
                raise VerificationFailure("Remote authority session mismatch")
            changed_refresh = (
                (
                    await connection.execute(
                        sa.select(refresh_credentials).where(
                            refresh_credentials.c.session_id.in_(
                                [item["id"] for item in changed_sessions]
                            )
                        )
                    )
                )
                .mappings()
                .all()
            )
            if len(changed_refresh) != 3 or any(
                item["consumed_at"] is not None for item in changed_refresh
            ):
                raise VerificationFailure("Remote authority unexpected refresh")
            for action, expected in [("user.create", 1), ("user.status.update", 2)]:
                count = await connection.scalar(
                    sa.select(sa.func.count())
                    .select_from(security_audit_events)
                    .where(
                        security_audit_events.c.actor_id == user,
                        security_audit_events.c.target_id == changed["id"],
                        security_audit_events.c.action == action,
                        security_audit_events.c.outcome == "success",
                    )
                )
                if count != expected:
                    raise VerificationFailure("Remote authority audit mismatch")
            switch = (
                (
                    await connection.execute(
                        sa.select(users, roles.c.code.label("role_code"))
                        .join(roles, users.c.role_id == roles.c.id)
                        .where(users.c.username == "browser_cookie_switch")
                    )
                )
                .mappings()
                .one()
            )
            if (
                switch["role_code"] != "user"
                or switch["principal_type"] != "human"
                or switch["status"] != "active"
                or switch["must_change_password"]
                or switch["password_expires_at"] is not None
                or switch["auth_epoch"] != 2
                or not switch["password_hash"].startswith("$argon2id$")
            ):
                raise VerificationFailure("Cookie switch state mismatch")
            switch_sessions = (
                (
                    await connection.execute(
                        sa.select(auth_sessions).where(auth_sessions.c.user_id == switch["id"])
                    )
                )
                .mappings()
                .all()
            )
            if (
                len(switch_sessions) != 2
                or any(item["revoked_at"] is None for item in switch_sessions)
                or {item["revocation_reason"] for item in switch_sessions}
                != {"password_change", "logout"}
            ):
                raise VerificationFailure("Cookie switch session mismatch")
            for item in switch_sessions:
                rotated = item["revocation_reason"] == "logout"
                credentials = (
                    (
                        await connection.execute(
                            sa.select(refresh_credentials).where(
                                refresh_credentials.c.session_id == item["id"]
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                if len(credentials) != (2 if rotated else 1) or sum(
                    value["consumed_at"] is not None for value in credentials
                ) != int(rotated):
                    raise VerificationFailure("Cookie switch credential mismatch")
                events = (
                    (
                        await connection.execute(
                            sa.select(security_audit_events.c.action).where(
                                security_audit_events.c.target_id == item["id"],
                                security_audit_events.c.outcome == "success",
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                expected = (
                    ["session.login", "session.refresh", "session.logout"]
                    if rotated
                    else ["session.login", "profile.password.change"]
                )
                if sorted(events) != sorted(expected):
                    raise VerificationFailure("Cookie switch audit mismatch")
            for actor, action in ((user, "user.create"),):
                count = await connection.scalar(
                    sa.select(sa.func.count())
                    .select_from(security_audit_events)
                    .where(
                        security_audit_events.c.actor_id == actor,
                        security_audit_events.c.target_id == switch["id"],
                        security_audit_events.c.action == action,
                        security_audit_events.c.outcome == "success",
                    )
                )
                if count != 1:
                    raise VerificationFailure("Cookie switch audit mismatch")
            if await connection.scalar(
                sa.select(sa.func.count())
                .select_from(api_tokens)
                .where(api_tokens.c.user_id == switch["id"])
            ):
                raise VerificationFailure("Cookie switch state mismatch")
            member = (
                (
                    await connection.execute(
                        sa.select(users, roles.c.code.label("role_code"))
                        .join(roles, users.c.role_id == roles.c.id)
                        .where(users.c.username == "browser_member")
                    )
                )
                .mappings()
                .one()
            )
            if (
                member["role_code"] != "user"
                or member["principal_type"] != "human"
                or member["status"] != "active"
                or member["must_change_password"]
                or member["password_expires_at"] is not None
                or member["auth_epoch"] != 2
                or not member["password_hash"].startswith("$argon2id$")
            ):
                raise VerificationFailure("Member password transition not persisted")
            member_sessions = (
                (
                    await connection.execute(
                        sa.select(auth_sessions).where(auth_sessions.c.user_id == member["id"])
                    )
                )
                .mappings()
                .all()
            )
            if (
                len(member_sessions) != 2
                or any(item["revoked_at"] is None for item in member_sessions)
                or {item["revocation_reason"] for item in member_sessions}
                != {"password_change", "self_revoke"}
            ):
                raise VerificationFailure("Member session revocations not persisted")
            token = (
                (
                    await connection.execute(
                        sa.select(api_tokens).where(api_tokens.c.user_id == member["id"])
                    )
                )
                .mappings()
                .one()
            )
            if (
                token["name"] != "browser-self-token"
                or token["created_by"] != member["id"]
                or token["revoked_at"] is None
                or len(token["secret_digest"]) != 32
                or token["expires_at"] - token["created_at"] != timedelta(days=1)
            ):
                raise VerificationFailure("Member Token lifecycle not persisted")
            scopes = (
                (
                    await connection.execute(
                        sa.select(permissions.c.code)
                        .join(
                            api_token_permissions,
                            permissions.c.id == api_token_permissions.c.permission_id,
                        )
                        .where(api_token_permissions.c.token_id == token["id"])
                    )
                )
                .scalars()
                .all()
            )
            if scopes != ["profile.read"]:
                raise VerificationFailure("Unexpected Token scope")
            for actor, target, action in (
                (user, member["id"], "user.create"),
                (member["id"], token["id"], "token.issue"),
                (member["id"], token["id"], "token.revoke"),
            ):
                count = await connection.scalar(
                    sa.select(sa.func.count())
                    .select_from(security_audit_events)
                    .where(
                        security_audit_events.c.actor_id == actor,
                        security_audit_events.c.target_id == target,
                        security_audit_events.c.action == action,
                        security_audit_events.c.outcome == "success",
                    )
                )
                if count != 1:
                    raise VerificationFailure("Expected one lifecycle audit")
            device = (
                (
                    await connection.execute(
                        sa.select(users, roles.c.code.label("role_code"))
                        .join(roles, users.c.role_id == roles.c.id)
                        .where(users.c.username == "browser_device")
                    )
                )
                .mappings()
                .one()
            )
            if (
                device["role_code"] != "api_user"
                or device["principal_type"] != "machine"
                or device["status"] != "active"
                or device["password_hash"] is not None
                or device["must_change_password"]
                or device["password_expires_at"] is not None
                or device["auth_epoch"] != 3
            ):
                raise VerificationFailure("Machine lifecycle not persisted")
            device_sessions = await connection.scalar(
                sa.select(sa.func.count())
                .select_from(auth_sessions)
                .where(auth_sessions.c.user_id == device["id"])
            )
            if device_sessions != 0:
                raise VerificationFailure("Machine unexpectedly has browser sessions")
            device_token = (
                (
                    await connection.execute(
                        sa.select(api_tokens).where(api_tokens.c.user_id == device["id"])
                    )
                )
                .mappings()
                .one()
            )
            if (
                device_token["name"] != "browser-device-token"
                or device_token["created_by"] != user
                or device_token["revoked_at"] is None
                or len(device_token["secret_digest"]) != 32
                or device_token["expires_at"] - device_token["created_at"] != timedelta(days=1)
            ):
                raise VerificationFailure("Delegated Token lifecycle not persisted")
            device_scopes = (
                (
                    await connection.execute(
                        sa.select(permissions.c.code)
                        .join(
                            api_token_permissions,
                            permissions.c.id == api_token_permissions.c.permission_id,
                        )
                        .where(api_token_permissions.c.token_id == device_token["id"])
                    )
                )
                .scalars()
                .all()
            )
            if device_scopes != ["profile.read"]:
                raise VerificationFailure("Unexpected delegated Token scope")
            if sum(item["reauthenticated_at"] is not None for item in sessions) != 5:
                raise VerificationFailure("Expected five reauthenticated administrator sessions")
            for target, action, expected in (
                (device["id"], "user.create", 1),
                (device_token["id"], "token.issue", 1),
                (device["id"], "user.status.update", 2),
            ):
                count = await connection.scalar(
                    sa.select(sa.func.count())
                    .select_from(security_audit_events)
                    .where(
                        security_audit_events.c.actor_id == user,
                        security_audit_events.c.target_id == target,
                        security_audit_events.c.action == action,
                        security_audit_events.c.outcome == "success",
                    )
                )
                if count != expected:
                    raise VerificationFailure("Machine lifecycle audit count mismatch")
            protected_admin = (
                (
                    await connection.execute(
                        sa.select(users, roles.c.code.label("role_code"))
                        .join(roles, users.c.role_id == roles.c.id)
                        .where(users.c.id == user)
                    )
                )
                .mappings()
                .one()
            )
            if (
                protected_admin["role_code"] != "super_admin"
                or protected_admin["status"] != "active"
                or protected_admin["principal_type"] != "human"
                or protected_admin["auth_epoch"] != 1
                or protected_admin["must_change_password"]
            ):
                raise VerificationFailure("Protected administrator changed")
            forbidden_mutations = await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(
                    security_audit_events.c.target_id == user,
                    security_audit_events.c.action.in_(
                        ["user.status.update", "user.role.update", "user.password.reset"]
                    ),
                    security_audit_events.c.outcome == "success",
                )
            )
            if forbidden_mutations != 0:
                raise VerificationFailure("Forbidden administrator mutation persisted")
            manager = (
                (
                    await connection.execute(
                        sa.select(users, roles.c.code.label("role_code"))
                        .join(roles, users.c.role_id == roles.c.id)
                        .where(users.c.username == "browser_manager")
                    )
                )
                .mappings()
                .one()
            )
            managed = (
                (
                    await connection.execute(
                        sa.select(users, roles.c.code.label("role_code"))
                        .join(roles, users.c.role_id == roles.c.id)
                        .where(users.c.username == "browser_managed")
                    )
                )
                .mappings()
                .one()
            )
            if (
                manager["role_code"] != "admin"
                or manager["principal_type"] != "human"
                or manager["status"] != "active"
                or manager["auth_epoch"] != 2
                or manager["must_change_password"]
                or manager["password_expires_at"] is not None
                or not manager["password_hash"].startswith("$argon2id$")
                or managed["role_code"] != "user"
                or managed["principal_type"] != "human"
                or managed["status"] != "active"
                or managed["auth_epoch"] != 6
                or not managed["must_change_password"]
                or managed["password_expires_at"] is None
                or not managed["password_hash"].startswith("$argon2id$")
            ):
                raise VerificationFailure("Managed identity lifecycle not persisted")
            for identity, expected_count in ((manager, 3), (managed, 5)):
                identity_sessions = (
                    (
                        await connection.execute(
                            sa.select(auth_sessions).where(
                                auth_sessions.c.user_id == identity["id"]
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                if len(identity_sessions) != expected_count or any(
                    item["revoked_at"] is None for item in identity_sessions
                ):
                    raise VerificationFailure("Managed sessions not revoked")
                reasons = [item["revocation_reason"] for item in identity_sessions]
                expected_reasons = (
                    ["password_change", "logout", "self_revoke"]
                    if identity["id"] == manager["id"]
                    else [
                        "password_change",
                        "password_change",
                        "user.password.reset",
                        "management_revoke",
                        "user.role.update",
                    ]
                )
                if sorted(reasons) != sorted(expected_reasons):
                    raise VerificationFailure("Managed session reasons mismatch")
            managed_token = (
                (
                    await connection.execute(
                        sa.select(api_tokens).where(api_tokens.c.user_id == managed["id"])
                    )
                )
                .mappings()
                .one()
            )
            if (
                managed_token["name"] != "browser-managed-token"
                or managed_token["created_by"] != managed["id"]
                or managed_token["revoked_at"] is None
                or len(managed_token["secret_digest"]) != 32
                or managed_token["expires_at"] - managed_token["created_at"] != timedelta(days=1)
            ):
                raise VerificationFailure("Conversion Token revocation not persisted")
            for actor, target, action, expected in (
                (user, manager["id"], "user.create", 1),
                (manager["id"], managed["id"], "user.create", 1),
                (manager["id"], managed["id"], "user.password.reset", 1),
                (manager["id"], managed["id"], "user.role.update", 2),
                (managed["id"], managed_token["id"], "token.issue", 1),
            ):
                count = await connection.scalar(
                    sa.select(sa.func.count())
                    .select_from(security_audit_events)
                    .where(
                        security_audit_events.c.actor_id == actor,
                        security_audit_events.c.target_id == target,
                        security_audit_events.c.action == action,
                        security_audit_events.c.outcome == "success",
                    )
                )
                if count != expected:
                    raise VerificationFailure("Managed lifecycle audit mismatch")
            session_audit = await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(
                    security_audit_events.c.actor_id == manager["id"],
                    security_audit_events.c.action == "session.revoke",
                    security_audit_events.c.outcome == "success",
                )
            )
            if session_audit != 2:
                raise VerificationFailure("Expected two other-session revocations")
            for mode, resets in (("lost", 2), ("incomplete", 1)):
                recovered = (
                    (
                        await connection.execute(
                            sa.select(users, roles.c.code.label("role_code"))
                            .join(roles, users.c.role_id == roles.c.id)
                            .where(users.c.username == f"browser_password_{mode}")
                        )
                    )
                    .mappings()
                    .one()
                )
                if (
                    recovered["status"] != "active"
                    or recovered["principal_type"] != "human"
                    or recovered["role_code"] != "user"
                    or recovered["auth_epoch"] != 1 + resets
                    or not recovered["must_change_password"]
                    or not recovered["password_hash"].startswith("$argon2id$")
                    or recovered["password_expires_at"] - recovered["updated_at"]
                    != timedelta(hours=24)
                ):
                    raise VerificationFailure("Password recovery state mismatch")
                recovered_sessions = (
                    (
                        await connection.execute(
                            sa.select(auth_sessions).where(
                                auth_sessions.c.user_id == recovered["id"]
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                if (
                    len(recovered_sessions) != 1
                    or recovered_sessions[0]["revoked_at"] is None
                    or recovered_sessions[0]["revocation_reason"] != "logout"
                    or recovered_sessions[0]["auth_epoch"] != recovered["auth_epoch"]
                ):
                    raise VerificationFailure("Password recovery session mismatch")
                recovered_refresh = (
                    (
                        await connection.execute(
                            sa.select(refresh_credentials).where(
                                refresh_credentials.c.session_id == recovered_sessions[0]["id"]
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                if len(recovered_refresh) != 1 or recovered_refresh[0]["consumed_at"] is not None:
                    raise VerificationFailure("Password recovery refresh mismatch")
                for actor, target, action, expected in (
                    (user, recovered["id"], "user.create", 1),
                    (user, recovered["id"], "user.password.reset", resets),
                    (recovered["id"], recovered_sessions[0]["id"], "session.login", 1),
                    (recovered["id"], recovered_sessions[0]["id"], "session.logout", 1),
                ):
                    count = await connection.scalar(
                        sa.select(sa.func.count())
                        .select_from(security_audit_events)
                        .where(
                            security_audit_events.c.actor_id == actor,
                            security_audit_events.c.target_id == target,
                            security_audit_events.c.action == action,
                            security_audit_events.c.outcome == "success",
                        )
                    )
                    if count != expected:
                        raise VerificationFailure("Password recovery audit mismatch")
            expiry = (
                (
                    await connection.execute(
                        sa.select(users, roles.c.code.label("role_code"))
                        .join(roles, users.c.role_id == roles.c.id)
                        .where(users.c.username == "browser_expiry")
                    )
                )
                .mappings()
                .one()
            )
            if (
                expiry["role_code"] != "api_user"
                or expiry["principal_type"] != "machine"
                or expiry["status"] != "active"
                or expiry["auth_epoch"] != 1
                or expiry["password_hash"] is not None
                or expiry["must_change_password"]
                or expiry["password_expires_at"] is not None
            ):
                raise VerificationFailure("Expiry machine state mismatch")
            expiry_sessions = await connection.scalar(
                sa.select(sa.func.count())
                .select_from(auth_sessions)
                .where(auth_sessions.c.user_id == expiry["id"])
            )
            if expiry_sessions != 0:
                raise VerificationFailure("Expiry machine session mismatch")
            expiry_token = (
                (
                    await connection.execute(
                        sa.select(api_tokens).where(api_tokens.c.user_id == expiry["id"])
                    )
                )
                .mappings()
                .one()
            )
            if (
                expiry_token["name"] != "browser-expiry-token"
                or expiry_token["created_by"] != user
                or expiry_token["revoked_at"] is None
                or len(expiry_token["secret_digest"]) != 32
                or expiry_token["expires_at"] - expiry_token["created_at"] != timedelta(days=1)
            ):
                raise VerificationFailure("Expiry Token state mismatch")
            expiry_scopes = (
                (
                    await connection.execute(
                        sa.select(permissions.c.code)
                        .join(
                            api_token_permissions,
                            permissions.c.id == api_token_permissions.c.permission_id,
                        )
                        .where(api_token_permissions.c.token_id == expiry_token["id"])
                    )
                )
                .scalars()
                .all()
            )
            if expiry_scopes != ["profile.read"]:
                raise VerificationFailure("Expiry Token scope mismatch")
            rotated_reauth = [
                item
                for item in sessions
                if item["last_refreshed_at"] > item["created_at"]
                and item["reauthenticated_at"] is not None
            ]
            if len(rotated_reauth) != 1 or rotated_reauth[0]["revocation_reason"] != "logout":
                raise VerificationFailure("Expiry rotation session mismatch")
            expiry_session = rotated_reauth[0]
            expiry_refresh = (
                (
                    await connection.execute(
                        sa.select(refresh_credentials).where(
                            refresh_credentials.c.session_id == expiry_session["id"]
                        )
                    )
                )
                .mappings()
                .all()
            )
            if (
                len(expiry_refresh) != 2
                or sum(v["consumed_at"] is not None for v in expiry_refresh) != 1
            ):
                raise VerificationFailure("Expiry rotation credential mismatch")
            expiry_events = (
                (
                    await connection.execute(
                        sa.select(security_audit_events).where(
                            security_audit_events.c.target_id == expiry_session["id"],
                            security_audit_events.c.outcome == "success",
                        )
                    )
                )
                .mappings()
                .all()
            )
            if sorted(v["action"] for v in expiry_events) != [
                "session.login",
                "session.logout",
                "session.reauthenticate",
                "session.reauthenticate",
                "session.refresh",
            ]:
                raise VerificationFailure("Expiry session audit mismatch")
            reauth_times = sorted(
                v["occurred_at"] for v in expiry_events if v["action"] == "session.reauthenticate"
            )
            if reauth_times[1] - reauth_times[0] <= timedelta(minutes=5):
                raise VerificationFailure("Expiry natural window mismatch")
            for target, action in (
                (expiry["id"], "user.create"),
                (expiry_token["id"], "token.issue"),
                (expiry_token["id"], "token.revoke"),
            ):
                count = await connection.scalar(
                    sa.select(sa.func.count())
                    .select_from(security_audit_events)
                    .where(
                        security_audit_events.c.actor_id == user,
                        security_audit_events.c.target_id == target,
                        security_audit_events.c.action == action,
                        security_audit_events.c.outcome == "success",
                    )
                )
                if count != 1:
                    raise VerificationFailure("Expiry lifecycle audit mismatch")
            nonexistent = await connection.scalar(
                sa.select(sa.func.count())
                .select_from(users)
                .where(users.c.username.like("browser_limit_%"))
            )
            if nonexistent != 0:
                raise VerificationFailure("Rate rejected identity persisted")
            blocked_manager = await connection.scalar(
                sa.select(sa.func.count())
                .select_from(users)
                .where(users.c.username == "blocked_manager")
            )
            if blocked_manager != 0:
                raise VerificationFailure("Forbidden privileged grant persisted")
            blocked = await connection.scalar(
                sa.select(sa.func.count())
                .select_from(users)
                .where(users.c.username == "blocked_member")
            )
            if blocked != 0:
                raise VerificationFailure("Forbidden creation persisted")
    finally:
        await engine.dispose()


def main() -> None:
    mode = sys.argv[1]
    if mode == "prepare":
        prepare()
    else:
        configure()
        if mode == "initialize":
            command.upgrade(Config("alembic.ini"), "head")
            admin = json.loads(Path("/credentials/admin.json").read_text())
            asyncio.run(
                initialize(admin["username"], "Browser job administrator", admin["password"])
            )
        elif mode == "serve":
            os.execvp(
                "uvicorn",
                [
                    "uvicorn",
                    "api_platform.bootstrap.app:create_app",
                    "--factory",
                    "--host",
                    "0.0.0.0",
                    "--port",
                    "8000",
                    "--no-access-log",
                    "--log-config",
                    "logging.json",
                ],
            )
        elif mode == "verify":
            asyncio.run(verify())
        else:
            raise RuntimeError("Unknown fixture mode")


if __name__ == "__main__":
    try:
        main()
    except VerificationFailure as error:
        # Only fixed identifiers are emitted; no exception, row, SQL or credential values.
        checks = {
            "Cookie switch state mismatch": "F63",
            "Cookie switch session mismatch": "F64",
            "Cookie switch credential mismatch": "F65",
            "Cookie switch audit mismatch": "F66",
            "Plain logout credential mismatch": "F61",
            "Plain logout audit mismatch": "F62",
            "Whole response session mismatch": "F58",
            "Whole response credential mismatch": "F59",
            "Whole response audit mismatch": "F60",
            "Expiry machine state mismatch": "F49",
            "Expiry machine session mismatch": "F50",
            "Expiry Token state mismatch": "F51",
            "Expiry Token scope mismatch": "F52",
            "Expiry rotation session mismatch": "F53",
            "Expiry rotation credential mismatch": "F54",
            "Expiry session audit mismatch": "F55",
            "Expiry natural window mismatch": "F56",
            "Expiry lifecycle audit mismatch": "F57",
            "Password recovery state mismatch": "F44",
            "Password recovery session mismatch": "F45",
            "Password recovery refresh mismatch": "F46",
            "Password recovery audit mismatch": "F47",
            "Rate rejected identity persisted": "F48",
            "Lost refresh session count mismatch": "F41",
            "Lost refresh credential mismatch": "F42",
            "Lost refresh audit mismatch": "F43",
            "Fault Token lifecycle mismatch": "F38",
            "Fault Token scope mismatch": "F39",
            "Fault Token audit mismatch": "F40",
            "Live role reduction state mismatch": "F34",
            "Live role reduction refresh mismatch": "F35",
            "Live role reduction audit mismatch": "F36",
            "Reduced role forbidden creation persisted": "F37",
            "Remote authority lifecycle mismatch": "F30",
            "Remote authority session mismatch": "F31",
            "Remote authority unexpected refresh": "F32",
            "Remote authority audit mismatch": "F33",
            "Cross-tab replay did not revoke exactly one session": "F27",
            "Cross-tab refresh count mismatch": "F28",
            "Cross-tab replay audit mismatch": "F29",
            "Rejected security operation changed session": "F24",
            "Rejected refresh consumed or issued credential": "F25",
            "Rejected security operation wrote success audit": "F26",
            "Expected twenty-nine revoked administrator sessions": "F01",
            "Expected nineteen consumed refresh credentials": "F02",
            "Member password transition not persisted": "F03",
            "Member session revocations not persisted": "F04",
            "Member Token lifecycle not persisted": "F05",
            "Unexpected Token scope": "F06",
            "Expected one lifecycle audit": "F07",
            "Machine lifecycle not persisted": "F08",
            "Machine unexpectedly has browser sessions": "F09",
            "Delegated Token lifecycle not persisted": "F10",
            "Unexpected delegated Token scope": "F11",
            "Expected five reauthenticated administrator sessions": "F12",
            "Machine lifecycle audit count mismatch": "F13",
            "Protected administrator changed": "F14",
            "Forbidden administrator mutation persisted": "F15",
            "Managed identity lifecycle not persisted": "F16",
            "Managed sessions not revoked": "F17",
            "Managed session reasons mismatch": "F18",
            "Conversion Token revocation not persisted": "F19",
            "Managed lifecycle audit mismatch": "F20",
            "Expected two other-session revocations": "F21",
            "Forbidden privileged grant persisted": "F22",
            "Forbidden creation persisted": "F23",
        }
        code = checks.get(str(error), "unclassified")
        print(f"Browser fixture verification failed: {code}", file=sys.stderr)
        raise SystemExit(1) from None
    except Exception:
        print(
            "Browser fixture step failed; sensitive diagnostic details suppressed.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
