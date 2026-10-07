import asyncio
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from test_auth_http_integration import real_http as real_http
from test_identity_http_integration import login_headers
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case
from test_user_lifecycle_integration import make_available, target_login
from test_users_integration import create, reauthenticate, set_role

from api_platform.infrastructure.identity_management import (
    SqlManagementRepository,
    SqlManagementWork,
)
from api_platform.infrastructure.identity_schema import auth_sessions, security_audit_events
from api_platform.infrastructure.token_limiter import RedisTokenLimiter

pytestmark = pytest.mark.integration


async def target(case, app, client, headers, engine):
    data = (await create(client, headers)).json()["data"]
    uid = UUID(data["id"])
    await make_available(engine, uid)
    auth = await target_login(case, app, data)
    sid = app.state.authentication._identity.access_tokens.verify(
        auth["Authorization"][7:]
    ).session_id
    return uid, sid, auth


async def test_session_target_filter_and_concurrent_idempotent_revoke(real_http, identity_engine):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    uid, sid, auth = await target(case, app, client, headers, identity_engine)
    uid2, sid2, _ = await target(case, app, client, headers, identity_engine)
    response = await client.get(f"/api/v1/users/{uid}/sessions?page_size=1", headers=headers)
    assert response.status_code == 200 and response.json()["data"]["total"] == 1
    assert response.json()["data"]["items"][0]["id"] == str(sid)
    assert not response.json()["data"]["items"][0]["is_current"]
    assert (await client.get(f"/api/v1/users/{uid}/sessions?page=2", headers=headers)).json()[
        "data"
    ]["items"] == []
    for wrong in (sid2, uuid4()):
        assert (
            await client.delete(f"/api/v1/users/{uid}/sessions/{wrong}", headers=headers)
        ).status_code == 404
    path = f"/api/v1/users/{uid}/sessions/{sid}"
    responses = await asyncio.gather(
        client.delete(path, headers=headers), client.delete(path, headers=headers)
    )
    assert all(r.status_code == 200 and "set-cookie" not in r.headers for r in responses)
    assert (await client.get("/api/v1/me", headers=auth)).status_code == 401
    async with identity_engine.connect() as conn:
        events = (
            (
                await conn.execute(
                    sa.select(security_audit_events).where(
                        security_audit_events.c.action == "session.revoke"
                    )
                )
            )
            .mappings()
            .all()
        )
        assert len(events) == 1 and events[0]["target_id"] == sid
        assert events[0]["request_id"] in {r.headers["x-request-id"] for r in responses}
        assert (
            await conn.scalar(
                sa.select(auth_sessions.c.revoked_at).where(auth_sessions.c.id == sid2)
            )
            is None
        )


@pytest.mark.parametrize("failure", ["audit", "commit"])
async def test_management_revoke_failure_rolls_back(real_http, identity_engine, failure):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    uid, sid, auth = await target(case, app, client, headers, identity_engine)
    with patch.object(
        SqlManagementRepository if failure == "audit" else SqlManagementWork,
        failure,
        AsyncMock(side_effect=RuntimeError),
    ):
        response = await client.delete(f"/api/v1/users/{uid}/sessions/{sid}", headers=headers)
    assert response.status_code == 500
    assert (await client.get("/api/v1/me", headers=auth)).status_code == 200
    async with identity_engine.connect() as conn:
        assert (
            await conn.scalar(
                sa.select(auth_sessions.c.revoked_at).where(auth_sessions.c.id == sid)
            )
            is None
        )
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "session.revoke")
            )
            == 0
        )


async def test_management_scope_admin_user_machine_and_hidden_targets(real_http, identity_engine):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    uid, sid, auth = await target(case, app, client, headers, identity_engine)
    machine = (await create(client, headers, "api_user")).json()["data"]
    await reauthenticate(client, headers, case)
    privileged = (await create(client, headers, "admin")).json()["data"]
    async with identity_engine.begin() as conn:
        await set_role(conn, case, "admin")
    assert (await client.get(f"/api/v1/users/{uid}/sessions", headers=headers)).status_code == 200
    assert (await client.get(f"/api/v1/users/{machine['id']}/sessions", headers=headers)).json()[
        "data"
    ]["total"] == 0
    for hidden in (privileged["id"], str(uuid4())):
        assert (
            await client.get(f"/api/v1/users/{hidden}/sessions", headers=headers)
        ).status_code == 404
        assert (
            await client.delete(f"/api/v1/users/{hidden}/sessions/{sid}", headers=headers)
        ).status_code == 404
    assert (await client.get(f"/api/v1/users/{uid}/sessions", headers=auth)).status_code == 200
    assert (
        await client.get(f"/api/v1/users/{case['user']}/sessions", headers=auth)
    ).status_code == 404
    assert (
        await client.delete(f"/api/v1/users/{case['user']}/sessions/{sid}", headers=auth)
    ).status_code == 404
    assert (
        await client.delete(f"/api/v1/users/{uid}/sessions/{sid}", headers=headers)
    ).status_code == 200


async def test_current_session_requires_same_cookie_csrf_and_clears_cookie(real_http):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    sid = app.state.authentication._identity.access_tokens.verify(
        headers["Authorization"][7:]
    ).session_id
    path = f"/api/v1/users/{case['user']}/sessions/{sid}"
    assert (
        await client.delete(path, headers={"Authorization": headers["Authorization"]})
    ).status_code == 403
    assert (
        await client.delete(path, headers={**headers, "Cookie": "__Host-api_refresh=invalid"})
    ).status_code == 401
    assert (await client.get("/api/v1/me", headers=headers)).status_code == 200
    response = await client.delete(path, headers=headers)
    assert response.status_code == 200 and "__Host-api_refresh" not in client.cookies
    assert (await client.get("/api/v1/me", headers=headers)).status_code == 401


async def test_audit_super_only_stable_pagination_and_no_free_form_details(
    real_http, identity_engine
):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    await create(client, headers)
    async with identity_engine.begin() as conn:
        await conn.execute(
            security_audit_events.update().values(details={"private": "synthetic-private"})
        )
    first = await client.get("/api/v1/security/audit-events?page_size=1", headers=headers)
    second = await client.get("/api/v1/security/audit-events?page=2&page_size=1", headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json()["data"]["total"] == second.json()["data"]["total"] == 3
    assert first.json()["data"]["items"][0]["id"] != second.json()["data"]["items"][0]["id"]
    assert "synthetic-private" not in first.text + second.text and "details" not in first.text
    async with identity_engine.begin() as conn:
        await set_role(conn, case, "admin")
    assert (await client.get("/api/v1/security/audit-events", headers=headers)).status_code == 403
    assert (
        await client.get("/api/v1/security/audit-events?page=0", headers=headers)
    ).status_code == 403
    async with identity_engine.begin() as conn:
        await set_role(conn, case, "user")
    assert (await client.get("/api/v1/security/audit-events", headers=headers)).status_code == 403


async def test_machine_credentials_cannot_read_audit_or_manage_sessions(real_http):
    client, csrf, case, _ = real_http
    headers = await login_headers(client, csrf, case)
    token = (
        await client.post(
            f"/api/v1/users/{case['user']}/tokens",
            headers=headers,
            json={"name": "Fixture", "scopes": ["profile.read"]},
        )
    ).json()["data"]
    auth = {"Authorization": "Bearer " + token["token"]}
    try:
        for path in ("/api/v1/security/audit-events", f"/api/v1/users/{case['user']}/sessions"):
            assert (await client.get(path, headers=auth)).status_code == 403
        assert (
            await client.delete(f"/api/v1/users/{case['user']}/sessions/{uuid4()}", headers=auth)
        ).status_code == 403
    finally:
        await case["redis"].delete(RedisTokenLimiter.key(UUID(token["id"])))


async def test_permission_change_before_write_locks_is_revalidated(real_http, identity_engine):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    uid, sid, auth = await target(case, app, client, headers, identity_engine)
    original = SqlManagementRepository.user
    changed = False

    async def racing_user(repo, user_id, *, lock=False):
        nonlocal changed
        if lock and not changed:
            changed = True
            async with identity_engine.begin() as conn:
                await set_role(conn, case, "user")
        return await original(repo, user_id, lock=lock)

    with patch.object(SqlManagementRepository, "user", racing_user):
        response = await client.delete(f"/api/v1/users/{uid}/sessions/{sid}", headers=headers)
    assert response.status_code == 404
    assert (await client.get("/api/v1/me", headers=auth)).status_code == 200
    async with identity_engine.connect() as conn:
        assert (
            await conn.scalar(
                sa.select(auth_sessions.c.revoked_at).where(auth_sessions.c.id == sid)
            )
            is None
        )


async def test_temporary_account_cannot_use_management_or_audit_aliases(real_http):
    client, csrf, case, app = real_http
    headers = await login_headers(client, csrf, case)
    data = (await create(client, headers)).json()["data"]
    auth = await target_login(case, app, data)
    sid = app.state.authentication._identity.access_tokens.verify(
        auth["Authorization"][7:]
    ).session_id
    for path in (f"/api/v1/users/{data['id']}/sessions", "/api/v1/security/audit-events"):
        response = await client.get(path, headers=auth)
        assert (
            response.status_code == 403
            and response.json()["data"]["error_code"] == "AUTH_PASSWORD_CHANGE_REQUIRED"
        )
    assert (
        await client.delete(f"/api/v1/users/{data['id']}/sessions/{sid}", headers=headers)
    ).status_code == 200
