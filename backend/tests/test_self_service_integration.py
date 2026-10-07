import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from test_auth_http_integration import real_http as real_http
from test_identity_http_integration import login_headers
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case

from api_platform.infrastructure.identity_schema import auth_sessions, security_audit_events, users
from api_platform.infrastructure.identity_self_service import SqlSelfRepository
from api_platform.infrastructure.token_limiter import RedisTokenLimiter

pytestmark = pytest.mark.integration


async def another_session(case, app):
    context = await case["store"].create()
    tokens, csrf = await app.state.authentication.login(
        case["username"],
        case["password"],
        context.prelogin_token,
        context.csrf_token,
        "https://platform.example.test",
        case["address"],
    )
    return tokens, csrf


@pytest.mark.parametrize("temporary", [False, True])
async def test_password_change_revokes_every_session_and_preserves_api_token(
    real_http, identity_engine, temporary
):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    second, _ = await another_session(case, app)
    created = await client.post(
        f"/api/v1/users/{case['user']}/tokens",
        headers=headers,
        json={"name": "Fixture", "scopes": ["profile.read"]},
    )
    assert created.status_code == 201
    token, tid = created.json()["data"]["token"], UUID(created.json()["data"]["id"])
    if temporary:
        async with identity_engine.begin() as conn:
            await conn.execute(
                users.update()
                .where(users.c.id == case["user"])
                .values(
                    must_change_password=True,
                    password_expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
            )
    new = secrets.token_hex(32)
    old_cookie = client.cookies["__Host-api_refresh"]
    try:
        response = await client.put(
            "/api/v1/me/password",
            headers=headers,
            json={"current_password": case["password"], "new_password": new},
        )
        assert response.status_code == 200 and "__Host-api_refresh" not in client.cookies
        for access in (headers["Authorization"], "Bearer " + second.access_token):
            assert (
                await client.get("/api/v1/me", headers={"Authorization": access})
            ).status_code == 401
        response = await client.post(
            "/api/v1/auth/refresh",
            headers={
                "Cookie": "__Host-api_refresh=" + old_cookie,
                "X-CSRF-Token": headers["X-CSRF-Token"],
            },
            json={},
        )
        assert response.status_code == 401
        assert (
            await client.get("/api/v1/me", headers={"Authorization": "Bearer " + token})
        ).status_code == 200
        async with identity_engine.connect() as conn:
            row = (
                (await conn.execute(sa.select(users).where(users.c.id == case["user"])))
                .mappings()
                .one()
            )
            assert (
                row["auth_epoch"] == 2
                and not row["must_change_password"]
                and row["password_expires_at"] is None
            )
            assert await case["passwords"].verify(new, row["password_hash"])
            assert not await case["passwords"].verify(case["password"], row["password_hash"])
            assert all(
                value is not None
                for value in await conn.scalars(sa.select(auth_sessions.c.revoked_at))
            )
        context = await client.post(
            "/api/v1/auth/context", headers={"X-CSRF-Bootstrap": "1"}, json={}
        )
        response = await client.post(
            "/api/v1/auth/login",
            headers={"X-CSRF-Token": context.json()["data"]["csrf_token"]},
            json={"username": case["username"], "password": new},
        )
        assert response.status_code == 200 and not response.json()["data"]["must_change_password"]
    finally:
        await case["redis"].delete(RedisTokenLimiter.key(tid))


@pytest.mark.parametrize(
    "failure,status", [("password", 401), ("policy", 422), ("audit", 500), ("race", 401)]
)
async def test_password_failure_keeps_credentials_and_sessions(
    real_http, identity_engine, failure, status
):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    new = secrets.token_hex(32)
    original = case["passwords"].hash

    async def racing_hash(password, username):
        encoded = await original(password, username)
        async with identity_engine.begin() as conn:
            await conn.execute(
                users.update()
                .where(users.c.id == case["user"])
                .values(password_hash="fixture-raced")
            )
        return encoded

    context = (
        patch.object(case["passwords"], "hash", racing_hash)
        if failure == "race"
        else patch.object(SqlSelfRepository, "audit", AsyncMock(side_effect=RuntimeError))
        if failure == "audit"
        else patch.object(case["passwords"], "hash", original)
    )
    with context:
        response = await client.put(
            "/api/v1/me/password",
            headers=headers,
            json={
                "current_password": "wrong" if failure == "password" else case["password"],
                "new_password": case["username"] + "password" if failure == "policy" else new,
            },
        )
    assert (
        response.status_code == status
        and "set-cookie" not in response.headers
        and new not in response.text
    )
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(users.c.auth_epoch)) == 1
        assert await conn.scalar(sa.select(auth_sessions.c.revoked_at)) is None
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "profile.password.change")
            )
            == 0
        )


async def test_session_pagination_other_revocation_and_current_logout(real_http, identity_engine):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    second, _ = await another_session(case, app)
    response = await client.get("/api/v1/me/sessions?page_size=1", headers=headers)
    assert response.status_code == 200 and response.json()["data"]["total"] == 2
    current = response.json()["data"]["items"][0]
    assert current["is_current"] and "nonce" not in response.text and "digest" not in response.text
    assert (await client.get("/api/v1/me/sessions?page=2&page_size=1", headers=headers)).json()[
        "data"
    ]["items"][0]["id"] == str(second.session_id)
    foreign_user, foreign_session = uuid4(), uuid4()
    async with identity_engine.begin() as conn:
        user = dict((await conn.execute(sa.select(users))).mappings().one())
        user.update(id=foreign_user, username="fixture_" + foreign_user.hex)
        await conn.execute(users.insert().values(**user))
        session = dict(
            (
                await conn.execute(
                    sa.select(auth_sessions).where(auth_sessions.c.id == second.session_id)
                )
            )
            .mappings()
            .one()
        )
        session.update(id=foreign_session, user_id=foreign_user)
        await conn.execute(auth_sessions.insert().values(**session))
    assert (await client.get("/api/v1/me/sessions", headers=headers)).json()["data"]["total"] == 2
    assert (
        await client.delete("/api/v1/me/sessions/" + str(foreign_session), headers=headers)
    ).status_code == 404
    with patch.object(SqlSelfRepository, "audit", AsyncMock(side_effect=RuntimeError)):
        response = await client.delete(
            "/api/v1/me/sessions/" + str(second.session_id), headers=headers
        )
    assert response.status_code == 500 and "set-cookie" not in response.headers
    assert (
        await client.get("/api/v1/me", headers={"Authorization": "Bearer " + second.access_token})
    ).status_code == 200
    for _ in range(2):
        response = await client.delete(
            "/api/v1/me/sessions/" + str(second.session_id), headers=headers
        )
        assert response.status_code == 200 and "set-cookie" not in response.headers
    assert (
        await client.get("/api/v1/me", headers={"Authorization": "Bearer " + second.access_token})
    ).status_code == 401
    assert (
        await client.delete("/api/v1/me/sessions/" + str(uuid4()), headers=headers)
    ).status_code == 404
    response = await client.delete(
        "/api/v1/me/sessions/" + current["id"], headers={"Authorization": headers["Authorization"]}
    )
    assert response.status_code == 403
    response = await client.delete("/api/v1/me/sessions/" + current["id"], headers=headers)
    assert response.status_code == 200 and "__Host-api_refresh" not in client.cookies
    assert (await client.get("/api/v1/me", headers=headers)).status_code == 401


async def test_concurrent_password_changes_commit_once(real_http, identity_engine):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)

    async def change():
        return await client.put(
            "/api/v1/me/password",
            headers=headers,
            json={"current_password": case["password"], "new_password": secrets.token_hex(32)},
        )

    responses = await asyncio.gather(change(), change())
    assert sorted(response.status_code for response in responses) == [200, 401]
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(users.c.auth_epoch)) == 2
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "profile.password.change")
            )
            == 1
        )
