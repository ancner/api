import asyncio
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
from test_users_integration import create, reauthenticate, set_role

from api_platform.infrastructure.identity_schema import (
    api_tokens,
    auth_sessions,
    security_audit_events,
    users,
)
from api_platform.infrastructure.identity_users import SqlUserRepository, SqlUserWork
from api_platform.infrastructure.token_limiter import RedisTokenLimiter

pytestmark = pytest.mark.integration


async def test_same_type_role_reduction_is_checked_on_next_request(real_http, identity_engine):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    await reauthenticate(client, headers, case)
    data = (await create(client, headers, "admin")).json()["data"]
    uid = UUID(data["id"])
    await make_available(identity_engine, uid)
    target_headers = await target_login(case, app, data)
    assert (await create(client, target_headers)).status_code == 201
    response = await client.put(
        f"/api/v1/users/{uid}/role", headers=headers, json={"role_code": "user"}
    )
    assert response.status_code == 200
    assert (await create(client, target_headers)).status_code == 403
    profile = await client.get("/api/v1/me", headers=target_headers)
    assert profile.status_code == 200 and profile.json()["data"]["role"] == "user"


async def test_disable_rolls_back_user_sessions_and_tokens_with_failed_audit(
    real_http, identity_engine
):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    data = (await create(client, headers)).json()["data"]
    uid = UUID(data["id"])
    await make_available(identity_engine, uid)
    target_headers = await target_login(case, app, data)
    token = (
        await client.post(
            f"/api/v1/users/{uid}/tokens",
            headers=target_headers,
            json={"name": "Fixture", "scopes": ["profile.read"]},
        )
    ).json()["data"]
    try:
        with patch.object(SqlUserRepository, "audit", AsyncMock(side_effect=RuntimeError)):
            response = await client.put(
                f"/api/v1/users/{uid}/status", headers=headers, json={"status": "disabled"}
            )
        assert response.status_code == 500
        assert (await client.get("/api/v1/me", headers=target_headers)).status_code == 200
        assert (
            await client.get("/api/v1/me", headers={"Authorization": "Bearer " + token["token"]})
        ).status_code == 200
        async with identity_engine.connect() as conn:
            assert await conn.scalar(sa.select(users.c.auth_epoch).where(users.c.id == uid)) == 1
            assert (
                await conn.scalar(
                    sa.select(api_tokens.c.revoked_at).where(api_tokens.c.user_id == uid)
                )
                is None
            )
    finally:
        await case["redis"].delete(RedisTokenLimiter.key(UUID(token["id"])))


async def target_login(case, app, data):
    context = await case["store"].create()
    tokens, _ = await app.state.authentication.login(
        data["username"],
        data["temporary_password"],
        context.prelogin_token,
        context.csrf_token,
        "https://platform.example.test",
        case["address"],
    )
    return {"Authorization": "Bearer " + tokens.access_token}


async def make_available(engine, user_id):
    async with engine.begin() as conn:
        await conn.execute(
            users.update()
            .where(users.c.id == user_id)
            .values(must_change_password=False, password_expires_at=None)
        )


async def test_disable_reenable_never_restores_credentials(real_http, identity_engine):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    data = (await create(client, headers)).json()["data"]
    uid = UUID(data["id"])
    await make_available(identity_engine, uid)
    target_headers = await target_login(case, app, data)
    token = (
        await client.post(
            f"/api/v1/users/{uid}/tokens",
            headers=target_headers,
            json={"name": "Fixture", "scopes": ["profile.read"]},
        )
    ).json()["data"]
    try:
        for status in ("disabled", "active"):
            response = await client.put(
                f"/api/v1/users/{uid}/status", headers=headers, json={"status": status}
            )
            assert response.status_code == 200
            for auth in (target_headers, {"Authorization": "Bearer " + token["token"]}):
                assert (await client.get("/api/v1/me", headers=auth)).status_code == 401
        async with identity_engine.connect() as conn:
            assert await conn.scalar(sa.select(users.c.auth_epoch).where(users.c.id == uid)) == 3
            assert await conn.scalar(
                sa.select(api_tokens.c.revoked_at).where(api_tokens.c.user_id == uid)
            )
            assert await conn.scalar(
                sa.select(auth_sessions.c.revoked_at).where(auth_sessions.c.user_id == uid)
            )
    finally:
        await case["redis"].delete(RedisTokenLimiter.key(UUID(token["id"])))


async def test_password_reset_once_revokes_sessions_preserves_token(real_http, identity_engine):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    data = (await create(client, headers)).json()["data"]
    uid = UUID(data["id"])
    await make_available(identity_engine, uid)
    target_headers = await target_login(case, app, data)
    token = (
        await client.post(
            f"/api/v1/users/{uid}/tokens",
            headers=target_headers,
            json={"name": "Fixture", "scopes": ["profile.read"]},
        )
    ).json()["data"]
    try:
        assert (
            await client.post(f"/api/v1/users/{uid}/password-reset", headers=headers, json={})
        ).status_code == 403
        await reauthenticate(client, headers, case)
        response = await client.post(
            f"/api/v1/users/{uid}/password-reset", headers=headers, json={}
        )
        assert response.status_code == 200
        result = response.json()["data"]
        assert result["temporary_password"] != data["temporary_password"]
        assert (await client.get("/api/v1/me", headers=target_headers)).status_code == 401
        assert (
            await client.get("/api/v1/me", headers={"Authorization": "Bearer " + token["token"]})
        ).status_code == 200
        temporary_headers = await target_login(case, app, result)
        assert (await client.get("/api/v1/users", headers=temporary_headers)).status_code == 403
        async with identity_engine.connect() as conn:
            row = (await conn.execute(sa.select(users).where(users.c.id == uid))).mappings().one()
            assert row["auth_epoch"] == 2 and row["must_change_password"]
            assert row["password_expires_at"] - row["updated_at"] == timedelta(hours=24)
            assert await case["passwords"].verify(
                result["temporary_password"], row["password_hash"]
            )
            audit = (
                (
                    await conn.execute(
                        sa.select(security_audit_events).where(
                            security_audit_events.c.action == "user.password.reset"
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert result["temporary_password"] not in str(audit)
            assert audit["request_id"] == response.headers["x-request-id"]
    finally:
        await case["redis"].delete(RedisTokenLimiter.key(UUID(token["id"])))


async def test_role_conversion_clears_password_and_revokes_machine_token(
    real_http, identity_engine
):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    data = (await create(client, headers)).json()["data"]
    uid = UUID(data["id"])
    target_headers = await target_login(case, app, data)
    response = await client.put(
        f"/api/v1/users/{uid}/role", headers=headers, json={"role_code": "api_user"}
    )
    assert response.status_code == 200 and "temporary_password" not in response.json()["data"]
    assert (await client.get("/api/v1/me", headers=target_headers)).status_code == 401
    await reauthenticate(client, headers, case)
    token = (
        await client.post(
            f"/api/v1/users/{uid}/tokens",
            headers=headers,
            json={"name": "Fixture", "scopes": ["profile.read"]},
        )
    ).json()["data"]
    try:
        async with identity_engine.connect() as conn:
            row = (await conn.execute(sa.select(users).where(users.c.id == uid))).mappings().one()
            assert row["password_hash"] is None and not row["must_change_password"]
        response = await client.put(
            f"/api/v1/users/{uid}/role", headers=headers, json={"role_code": "user"}
        )
        assert response.status_code == 200 and response.json()["data"]["must_change_password"]
        assert response.json()["data"]["temporary_password"] != data["temporary_password"]
        assert (
            await client.get("/api/v1/me", headers={"Authorization": "Bearer " + token["token"]})
        ).status_code == 401
        assert (
            await client.get(
                "/api/v1/me", headers=await target_login(case, app, response.json()["data"])
            )
        ).status_code == 200
    finally:
        await case["redis"].delete(RedisTokenLimiter.key(UUID(token["id"])))


@pytest.mark.parametrize(
    "suffix,payload", [("status", {"status": "disabled"}), ("role", {"role_code": "admin"})]
)
async def test_last_admin_ignores_temporary_admins(real_http, identity_engine, suffix, payload):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    path = f"/api/v1/users/{case['user']}/{suffix}"
    assert (await client.put(path, headers=headers, json=payload)).status_code == 403
    await reauthenticate(client, headers, case)
    assert (await create(client, headers, "super_admin")).status_code == 201
    response = await client.put(path, headers=headers, json=payload)
    assert (
        response.status_code == 409
        and response.json()["data"]["error_code"] == "LAST_ADMIN_REQUIRED"
    )
    async with identity_engine.connect() as conn:
        assert (
            await conn.scalar(sa.select(users.c.auth_epoch).where(users.c.id == case["user"])) == 1
        )


async def test_two_admins_concurrently_disable_self_cannot_remove_last(real_http, identity_engine):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    await reauthenticate(client, headers, case)
    data = (await create(client, headers, "super_admin")).json()["data"]
    uid = UUID(data["id"])
    await make_available(identity_engine, uid)
    second = await target_login(case, app, data)
    async with identity_engine.begin() as conn:
        await conn.execute(auth_sessions.update().values(reauthenticated_at=datetime.now(UTC)))
    responses = await asyncio.gather(
        *[
            client.put(f"/api/v1/users/{target}/status", headers=auth, json={"status": "disabled"})
            for target, auth in [(case["user"], headers), (uid, second)]
        ]
    )
    assert sorted(r.status_code for r in responses) == [200, 409]
    async with identity_engine.connect() as conn:
        assert (
            await conn.scalar(
                sa.select(sa.func.count()).select_from(users).where(users.c.status == "active")
            )
            == 1
        )
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "user.status.update")
            )
            == 1
        )


async def test_admin_scope_and_privilege_escalation_denied(real_http, identity_engine):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    data = (await create(client, headers)).json()["data"]
    machine = (await create(client, headers, "api_user")).json()["data"]
    await reauthenticate(client, headers, case)
    privileged = (await create(client, headers, "admin")).json()["data"]
    async with identity_engine.begin() as conn:
        await set_role(conn, case, "admin")
    for target in (privileged["id"], str(uuid4())):
        assert (
            await client.put(f"/api/v1/users/{target}/status", headers=headers, json={})
        ).status_code == 404
    assert (
        await client.put(
            f"/api/v1/users/{case['user']}/role", headers=headers, json={"role_code": "user"}
        )
    ).status_code == 403
    for role in ("admin", "super_admin"):
        assert (
            await client.put(
                f"/api/v1/users/{data['id']}/role", headers=headers, json={"role_code": role}
            )
        ).status_code == 403
    for target in (str(case["user"]), machine["id"]):
        assert (
            await client.post(f"/api/v1/users/{target}/password-reset", headers=headers, json={})
        ).status_code == 403
    assert (
        await client.put(
            f"/api/v1/users/{data['id']}/status", headers=headers, json={"status": "disabled"}
        )
    ).status_code == 200


@pytest.mark.parametrize("failure", ["audit", "commit", "epoch_race", "permission_race"])
async def test_reset_failure_or_snapshot_race_does_not_change_password(
    real_http, identity_engine, failure
):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    data = (await create(client, headers)).json()["data"]
    uid = UUID(data["id"])
    await reauthenticate(client, headers, case)
    original = case["passwords"].hash
    async with identity_engine.connect() as conn:
        old = await conn.scalar(sa.select(users.c.password_hash).where(users.c.id == uid))

    async def racing_hash(password, username):
        encoded = await original(password, username)
        async with identity_engine.begin() as conn:
            if failure == "permission_race":
                await set_role(conn, case, "user")
            else:
                await conn.execute(users.update().where(users.c.id == uid).values(auth_epoch=2))
        return encoded

    context = (
        patch.object(case["passwords"], "hash", racing_hash)
        if failure.endswith("race")
        else patch.object(
            SqlUserRepository if failure == "audit" else SqlUserWork,
            failure,
            AsyncMock(side_effect=RuntimeError),
        )
    )
    with context:
        response = await client.post(
            f"/api/v1/users/{uid}/password-reset", headers=headers, json={}
        )
    assert (
        response.status_code
        == {"audit": 500, "commit": 500, "epoch_race": 409, "permission_race": 403}[failure]
    )
    assert "temporary_password" not in response.text
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(users.c.password_hash).where(users.c.id == uid)) == old
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "user.password.reset")
            )
            == 0
        )
