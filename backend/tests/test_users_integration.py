import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from test_auth_http_integration import ORIGIN
from test_auth_http_integration import real_http as real_http
from test_identity_http_integration import login_headers
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case

from api_platform.infrastructure.identity_schema import (
    auth_sessions,
    roles,
    security_audit_events,
    users,
)
from api_platform.infrastructure.identity_users import SqlUserRepository, SqlUserWork
from api_platform.infrastructure.token_limiter import RedisTokenLimiter

pytestmark = pytest.mark.integration


async def create(client, headers, role="user", username=None):
    return await client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "username": username or "fixture_" + uuid4().hex,
            "display_name": "Fixture",
            "role_code": role,
        },
    )


async def reauthenticate(client, headers, case):
    response = await client.post(
        "/api/v1/auth/reauthenticate", headers=headers, json={"password": case["password"]}
    )
    assert response.status_code == 200


async def set_role(conn, case, code):
    role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == code))
    await conn.execute(users.update().where(users.c.id == case["user"]).values(role_id=role))


async def test_human_once_password_and_temporary_login_to_change(real_http, identity_engine):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    response = await create(client, headers, username="  Fixture_New  ")
    assert response.status_code == 201
    data = response.json()["data"]
    user_id, temporary = UUID(data["id"]), data["temporary_password"]
    assert data["username"] == "fixture_new" and data["must_change_password"]
    async with identity_engine.connect() as conn:
        row = (await conn.execute(sa.select(users).where(users.c.id == user_id))).mappings().one()
        assert temporary not in str(row) and await case["passwords"].verify(
            temporary, row["password_hash"]
        )
        assert row["password_expires_at"] - row["created_at"] == timedelta(hours=24)
        audit = (
            (
                await conn.execute(
                    sa.select(security_audit_events).where(
                        security_audit_events.c.action == "user.create"
                    )
                )
            )
            .mappings()
            .one()
        )
        assert (
            audit["target_id"] == user_id
            and audit["request_id"] == response.headers["x-request-id"]
        )
        assert temporary not in str(audit)
    for path in ("/api/v1/users", "/api/v1/users/" + str(user_id)):
        response = await client.get(path, headers=headers)
        assert temporary not in response.text and "password_hash" not in response.text
    async with AsyncClient(
        transport=ASGITransport(app, client=(case["address"], 12345)),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN},
    ) as newcomer:
        context = await newcomer.post(
            "/api/v1/auth/context", headers={"X-CSRF-Bootstrap": "1"}, json={}
        )
        response = await newcomer.post(
            "/api/v1/auth/login",
            headers={"X-CSRF-Token": context.json()["data"]["csrf_token"]},
            json={"username": data["username"], "password": temporary},
        )
        assert response.status_code == 200 and response.json()["data"]["must_change_password"]
        auth = {
            "Authorization": "Bearer " + response.json()["data"]["access_token"],
            "X-CSRF-Token": response.json()["data"]["csrf_token"],
        }
        assert (await newcomer.get("/api/v1/users", headers=auth)).status_code == 403
        response = await newcomer.put(
            "/api/v1/me/password",
            headers=auth,
            json={"current_password": temporary, "new_password": secrets.token_hex(32)},
        )
        assert response.status_code == 200


async def test_machine_creation_and_token_cannot_manage_users(real_http, identity_engine):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    response = await create(client, headers, "api_user")
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["principal_type"] == "machine" and "temporary_password" not in data
    async with identity_engine.connect() as conn:
        row = (
            (await conn.execute(sa.select(users).where(users.c.id == UUID(data["id"]))))
            .mappings()
            .one()
        )
        assert (
            row["password_hash"] is None
            and row["password_expires_at"] is None
            and not row["must_change_password"]
        )
    response = await client.post(
        f"/api/v1/users/{case['user']}/tokens",
        headers=headers,
        json={"name": "Fixture", "scopes": ["profile.read"]},
    )
    assert response.status_code == 201
    token = response.json()["data"]
    try:
        bearer = {"Authorization": "Bearer " + token["token"]}
        for path in ("/api/v1/roles", "/api/v1/users", "/api/v1/users/" + data["id"]):
            assert (await client.get(path, headers=bearer)).status_code == 403
        assert (await create(client, bearer)).status_code == 403
    finally:
        await case["redis"].delete(RedisTokenLimiter.key(UUID(token["id"])))


async def test_visibility_roles_and_assignment_matrix(real_http, identity_engine):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    user = (await create(client, headers)).json()["data"]
    machine = (await create(client, headers, "api_user")).json()["data"]
    await reauthenticate(client, headers, case)
    admin_response = await create(client, headers, "admin")
    assert admin_response.status_code == 201
    admin = admin_response.json()["data"]
    assert (await client.get("/api/v1/users", headers=headers)).json()["data"]["total"] == 4
    async with identity_engine.begin() as conn:
        await set_role(conn, case, "admin")
    listed = (await client.get("/api/v1/users", headers=headers)).json()["data"]
    assert listed["total"] == 3 and {row["id"] for row in listed["items"]} == {
        str(case["user"]),
        user["id"],
        machine["id"],
    }
    for target in (admin["id"], str(uuid4())):
        response = await client.get("/api/v1/users/" + target, headers=headers)
        assert response.status_code == 404 and "username" not in response.text
    choices = (await client.get("/api/v1/roles", headers=headers)).json()["data"]["items"]
    assert {role["code"] for role in choices} == {"admin", "user", "api_user"}
    assert not next(role for role in choices if role["code"] == "admin")["assignable"]
    assert (await create(client, headers, "super_admin")).status_code == 403
    assert (await create(client, headers, "admin")).status_code == 403
    assert (await create(client, headers)).status_code == 201
    async with identity_engine.begin() as conn:
        await set_role(conn, case, "user")
    listed = (await client.get("/api/v1/users", headers=headers)).json()["data"]
    assert listed["total"] == 1 and listed["items"][0]["id"] == str(case["user"])
    assert (await create(client, headers)).status_code == 403
    assert (await client.post("/api/v1/users", headers=headers, json={})).status_code == 403
    choices = (await client.get("/api/v1/roles", headers=headers)).json()["data"]["items"]
    assert len(choices) == 1 and choices[0]["code"] == "user" and not choices[0]["assignable"]


@pytest.mark.parametrize("role", ["admin", "super_admin"])
async def test_privileged_creation_requires_current_recent_session(
    real_http, identity_engine, role
):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    response = await create(client, headers, role)
    assert (
        response.status_code == 403
        and response.json()["data"]["error_code"] == "AUTH_REAUTH_REQUIRED"
    )
    await reauthenticate(client, headers, case)
    async with identity_engine.begin() as conn:
        await conn.execute(
            auth_sessions.update().values(
                reauthenticated_at=datetime.now(UTC) - timedelta(minutes=6)
            )
        )
    assert (await create(client, headers, role)).status_code == 403
    await reauthenticate(client, headers, case)
    assert (await create(client, headers, role)).status_code == 201


@pytest.mark.parametrize("failure", ["audit", "commit", "permission_race"])
async def test_creation_rolls_back_and_revalidates_after_hash(real_http, identity_engine, failure):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    username = "fixture_" + uuid4().hex
    original = case["passwords"].hash

    async def racing_hash(password, canonical):
        encoded = await original(password, canonical)
        async with identity_engine.begin() as conn:
            await set_role(conn, case, "user")
        return encoded

    context = (
        patch.object(case["passwords"], "hash", racing_hash)
        if failure == "permission_race"
        else patch.object(
            SqlUserRepository if failure == "audit" else SqlUserWork,
            failure,
            AsyncMock(side_effect=RuntimeError),
        )
    )
    with context:
        response = await create(client, headers, username=username)
    assert (
        response.status_code == (403 if failure == "permission_race" else 500)
        and "temporary_password" not in response.text
    )
    async with identity_engine.connect() as conn:
        assert (
            await conn.scalar(
                sa.select(sa.func.count()).select_from(users).where(users.c.username == username)
            )
            == 0
        )
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "user.create")
            )
            == 0
        )


async def test_canonical_username_conflict_is_atomic(real_http, identity_engine):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    username = "fixture_" + uuid4().hex
    responses = await asyncio.gather(
        create(client, headers, username=username),
        create(client, headers, username=username.upper()),
    )
    assert sorted(response.status_code for response in responses) == [201, 409]
    rejected = next(response for response in responses if response.status_code == 409)
    assert (
        rejected.json()["data"]["error_code"] == "IDENTITY_CONFLICT"
        and "temporary_password" not in rejected.text
    )
    async with identity_engine.connect() as conn:
        assert (
            await conn.scalar(
                sa.select(sa.func.count()).select_from(users).where(users.c.username == username)
            )
            == 1
        )
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "user.create")
            )
            == 1
        )
