from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from test_auth_http_integration import real_http as real_http
from test_auth_http_integration import sign_in
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case

from api_platform.infrastructure.identity_login import SqlLoginRepository
from api_platform.infrastructure.identity_schema import (
    auth_sessions,
    permissions,
    role_permissions,
    roles,
    security_audit_events,
    users,
)
from api_platform.infrastructure.token_limiter import RedisTokenLimiter

pytestmark = pytest.mark.integration


async def login_headers(client, csrf, case):
    response = await sign_in(client, csrf, case)
    assert response.status_code == 200
    data = response.json()["data"]
    return {"Authorization": "Bearer " + data["access_token"], "X-CSRF-Token": data["csrf_token"]}


async def test_token_http_lifecycle_and_current_authorization(real_http, identity_engine):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    path = f"/api/v1/users/{case['user']}/tokens"
    values, ids = [], []
    try:
        for _ in range(3):
            response = await client.post(
                path, headers=headers, json={"name": "Fixture", "scopes": ["profile.read"]}
            )
            assert response.status_code == 201
            data = response.json()["data"]
            values.append(data["token"])
            ids.append(data["id"])
        listed = await client.get(path + "?page_size=2", headers=headers)
        assert listed.status_code == 200 and listed.json()["data"]["total"] == 3
        assert [row["id"] for row in listed.json()["data"]["items"]] == ids[:2]
        assert (await client.get(path + "?page=2&page_size=2", headers=headers)).json()["data"][
            "items"
        ][0]["id"] == ids[2]
        assert all(value not in listed.text for value in values) and "digest" not in listed.text
        machine_headers = {"Authorization": "Bearer " + values[0]}
        profile = await client.get("/api/v1/me", headers=machine_headers)
        assert profile.status_code == 200
        assert profile.json()["data"]["actions"] == ["profile.read"]
        assert profile.json()["data"]["ranges"] == {"profile.read": ["self"]}
        assert (await client.get(path, headers=machine_headers)).status_code == 403
        assert (await client.post(path, headers=machine_headers, json={})).status_code == 403
        assert (
            await client.delete(path + "/" + ids[1], headers=machine_headers)
        ).status_code == 403
        for _ in range(2):
            assert (await client.delete(path + "/" + ids[0], headers=headers)).status_code == 200
        assert (await client.get("/api/v1/me", headers=machine_headers)).status_code == 401
        async with identity_engine.begin() as conn:
            role = await conn.scalar(sa.select(users.c.role_id).where(users.c.id == case["user"]))
            permission = await conn.scalar(
                sa.select(permissions.c.id).where(permissions.c.code == "profile.read")
            )
            await conn.execute(
                role_permissions.delete().where(
                    role_permissions.c.role_id == role,
                    role_permissions.c.permission_id == permission,
                )
            )
        assert (
            await client.get("/api/v1/me", headers={"Authorization": "Bearer " + values[1]})
        ).status_code == 403
    finally:
        if ids:
            await case["redis"].delete(
                *(RedisTokenLimiter.key(uuid4_id) for uuid4_id in [UUID(value) for value in ids])
            )


async def test_reauthentication_is_same_session_and_machine_management_atomic(
    real_http, identity_engine
):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    machine, now = uuid4(), datetime.now(UTC)
    async with identity_engine.begin() as conn:
        role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "api_user"))
        await conn.execute(
            users.insert().values(
                id=machine,
                username="machine_" + machine.hex,
                display_name="Fixture",
                principal_type="machine",
                role_id=role,
                status="active",
                password_hash=None,
                must_change_password=False,
                auth_epoch=1,
                created_at=now,
                updated_at=now,
            )
        )
    path = f"/api/v1/users/{machine}/tokens"
    payload = {"name": "Fixture", "scopes": ["profile.read"]}
    assert (await client.post(path, headers=headers, json=payload)).json()["data"][
        "error_code"
    ] == "AUTH_REAUTH_REQUIRED"
    response = await client.post(
        "/api/v1/auth/reauthenticate", headers=headers, json={"password": "wrong"}
    )
    assert response.status_code == 401 and "set-cookie" not in response.headers
    response = await client.post(
        "/api/v1/auth/reauthenticate", headers=headers, json={"password": case["password"]}
    )
    assert response.status_code == 200 and "set-cookie" not in response.headers
    created = await client.post(path, headers=headers, json=payload)
    assert created.status_code == 201
    tid = created.json()["data"]["id"]
    async with identity_engine.begin() as conn:
        await conn.execute(
            auth_sessions.update().values(reauthenticated_at=now - timedelta(minutes=6))
        )
    assert (await client.delete(path + "/" + tid, headers=headers)).json()["data"][
        "error_code"
    ] == "AUTH_REAUTH_REQUIRED"
    assert (
        await client.post(
            "/api/v1/auth/reauthenticate", headers=headers, json={"password": case["password"]}
        )
    ).status_code == 200
    assert (await client.delete(path + "/" + tid, headers=headers)).status_code == 200
    async with identity_engine.connect() as conn:
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "session.reauthenticate")
            )
            == 2
        )


@pytest.mark.parametrize(
    "change,expected",
    [
        ("csrf", 403),
        ("session", 401),
        ("consumed", 401),
        ("disabled", 401),
        ("temporary", 403),
        ("hash_race", 401),
        ("audit", 500),
    ],
)
async def test_reauthentication_rejection_preserves_session_marker(
    real_http, identity_engine, change, expected
):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    payload = {"password": case["password"]}
    if change == "csrf":
        headers["X-CSRF-Token"] = "invalid"
    elif change == "session":
        other = uuid4()
        async with identity_engine.begin() as conn:
            row = dict((await conn.execute(sa.select(auth_sessions))).mappings().one())
            row["id"] = other
            await conn.execute(auth_sessions.insert().values(**row))
        headers["Authorization"] = (
            "Bearer " + app.state.authentication._identity.access_tokens.issue(case["user"], other)
        )
    elif change == "consumed":
        old = client.cookies["__Host-api_refresh"]
        response = await client.post(
            "/api/v1/auth/refresh", json={}, headers={"X-CSRF-Token": headers["X-CSRF-Token"]}
        )
        assert response.status_code == 200
        headers["Cookie"] = "__Host-api_refresh=" + old
    elif change in {"disabled", "temporary"}:
        async with identity_engine.begin() as conn:
            values = (
                {"status": "disabled"}
                if change == "disabled"
                else {
                    "must_change_password": True,
                    "password_expires_at": datetime.now(UTC) + timedelta(hours=1),
                }
            )
            await conn.execute(users.update().where(users.c.id == case["user"]).values(**values))

    async def race(password, encoded):
        result = await original(password, encoded)
        # An independent transaction during Argon2 proves password work holds no user lock.
        async with identity_engine.begin() as conn:
            await conn.execute(
                users.update()
                .where(users.c.id == case["user"])
                .values(password_hash="fixture-changed")
            )
        return result

    original = case["passwords"].verify
    if change == "hash_race":
        context = patch.object(case["passwords"], "verify", race)
    else:
        context = (
            patch.object(SqlLoginRepository, "audit", AsyncMock(side_effect=RuntimeError))
            if change == "audit"
            else patch.object(case["passwords"], "verify", original)
        )
    with context:
        response = await client.post("/api/v1/auth/reauthenticate", headers=headers, json=payload)
    assert response.status_code == expected and case["password"] not in response.text
    assert response.headers["cache-control"] == "no-store"
    async with identity_engine.connect() as conn:
        assert all(
            value is None
            for value in await conn.scalars(sa.select(auth_sessions.c.reauthenticated_at))
        )
        assert all(
            value is None for value in await conn.scalars(sa.select(auth_sessions.c.revoked_at))
        )


async def test_hidden_token_target_and_temporary_restriction(real_http, identity_engine):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    async with identity_engine.begin() as conn:
        role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "user"))
        await conn.execute(users.update().where(users.c.id == case["user"]).values(role_id=role))
    response = await client.get(f"/api/v1/users/{uuid4()}/tokens", headers=headers)
    assert response.status_code == 404 and "total" not in response.text
    async with identity_engine.begin() as conn:
        await conn.execute(
            users.update()
            .where(users.c.id == case["user"])
            .values(
                must_change_password=True,
                password_expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
    response = await client.get(f"/api/v1/users/{case['user']}/tokens", headers=headers)
    assert (
        response.status_code == 403
        and response.json()["data"]["error_code"] == "AUTH_PASSWORD_CHANGE_REQUIRED"
    )
    profile = await client.get("/api/v1/me", headers=headers)
    assert profile.status_code == 200 and "token.issue" not in profile.json()["data"]["actions"]
