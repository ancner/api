from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated
from unittest.mock import AsyncMock, patch

import pytest
import sqlalchemy as sa
from fastapi import Depends
from httpx import ASGITransport, AsyncClient
from pydantic import SecretBytes
from redis.exceptions import ConnectionError
from sqlalchemy.ext.asyncio import AsyncEngine
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case

from api_platform.application.identity_sessions import SessionUser
from api_platform.bootstrap.app import create_app
from api_platform.bootstrap.auth_resources import IdentityResources
from api_platform.bootstrap.resources import Resources
from api_platform.bootstrap.settings import Settings
from api_platform.infrastructure.access_tokens import RS256AccessTokens
from api_platform.infrastructure.identity_schema import auth_sessions
from api_platform.infrastructure.prelogin import RedisPreloginStore
from api_platform.infrastructure.refresh_limiter import RedisRefreshLimiter
from api_platform.presentation.auth import require_access_user, require_unrestricted_user

pytestmark = pytest.mark.integration
ORIGIN = "https://platform.example.test"
PREFIX = "/api/v1/auth/"


@pytest.fixture
async def real_http(settings: Settings, login_case: dict, signer: RS256AccessTokens):
    case = login_case
    identity = IdentityResources(
        signer, case["passwords"], SecretBytes(b"k" * 32), (ORIGIN,), False, case["dummy"]
    )

    @asynccontextmanager
    async def resources(_: Settings) -> AsyncIterator[Resources]:
        yield Resources(case["factory"], case["redis"], identity)

    app = create_app(settings, resource_factory=resources)

    @app.get("/test-current")
    async def current(user: Annotated[SessionUser, Depends(require_access_user)]):
        return {"id": str(user.id)}

    @app.get("/test-unrestricted")
    async def unrestricted(user: Annotated[SessionUser, Depends(require_unrestricted_user)]):
        return {"id": str(user.id)}

    keys: list[str] = []
    try:
        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app, client=(case["address"], 12345)),
                base_url=ORIGIN,
                headers={"Origin": ORIGIN},
            ) as client:
                response = await client.post(
                    PREFIX + "context", json={}, headers={"X-CSRF-Bootstrap": "1"}
                )
                assert response.status_code == 200
                keys.append(RedisPreloginStore.key(client.cookies["__Host-api_prelogin"]))
                csrf = response.json()["data"]["csrf_token"]
                yield client, csrf, case, app
    finally:
        async with case["factory"]() as session:
            ids = list(await session.scalars(sa.select(auth_sessions.c.id)))
        for session_id in ids:
            keys.extend(RedisRefreshLimiter.keys(session_id, case["address"]))
        if keys:
            await case["redis"].delete(*keys)


async def sign_in(client: AsyncClient, csrf: str, case: dict):
    return await client.post(
        PREFIX + "login",
        headers={"X-CSRF-Token": csrf},
        json={"username": case["username"], "password": case["password"]},
    )


async def test_real_http_rotation_and_logout_revokes_existing_jwt(real_http) -> None:
    client, csrf, case, app = real_http
    response = await sign_in(client, csrf, case)
    assert response.status_code == 200
    data = response.json()["data"]
    access, csrf = data["access_token"], data["csrf_token"]
    bearer = {"Authorization": "Bearer " + access}
    assert (await client.get("/test-current", headers=bearer)).status_code == 200
    for _ in range(2):
        response = await client.post(PREFIX + "context", json={}, headers={"X-CSRF-Bootstrap": "1"})
        assert response.json()["data"]["csrf_token"] == csrf
    old = client.cookies["__Host-api_refresh"]
    response = await client.post(PREFIX + "refresh", json={}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200 and client.cookies["__Host-api_refresh"] != old
    session_id = app.state.authentication._identity.access_tokens.verify(access).session_id
    ip_key = RedisRefreshLimiter.keys(session_id, case["address"])[1]
    assert await case["redis"].get(ip_key) == "1"  # Preflight and use case count once.
    assert (await client.get("/test-current", headers=bearer)).status_code == 200
    # A failing Redis adapter cannot prevent current-session logout.
    saved = client.cookies["__Host-api_refresh"]
    with patch.object(case["redis"], "execute_command", AsyncMock(side_effect=ConnectionError)):
        response = await client.post(PREFIX + "logout", json={}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200 and "__Host-api_refresh" not in client.cookies
    assert (await client.get("/test-current", headers=bearer)).status_code == 401
    response = await client.post(
        PREFIX + "logout",
        json={},
        headers={"X-CSRF-Token": csrf, "Cookie": "__Host-api_refresh=" + saved},
    )
    assert response.status_code == 200


async def test_real_http_old_context_does_not_revoke_but_refresh_replay_does(
    real_http,
    identity_engine: AsyncEngine,
) -> None:
    client, csrf, case, _ = real_http
    response = await sign_in(client, csrf, case)
    assert response.status_code == 200
    csrf = response.json()["data"]["csrf_token"]
    old = client.cookies["__Host-api_refresh"]
    assert (
        await client.post(PREFIX + "refresh", json={}, headers={"X-CSRF-Token": csrf})
    ).status_code == 200
    response = await client.post(
        PREFIX + "context",
        json={},
        headers={"X-CSRF-Bootstrap": "1", "Cookie": "__Host-api_refresh=" + old},
    )
    assert response.status_code == 401 and "Max-Age=0" in response.headers["set-cookie"]
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(auth_sessions.c.revoked_at)) is None
    response = await client.post(
        PREFIX + "refresh",
        json={},
        headers={"X-CSRF-Token": "bad", "Cookie": "__Host-api_refresh=" + old},
    )
    assert response.status_code == 403
    response = await client.post(
        PREFIX + "refresh",
        json={},
        headers={"X-CSRF-Token": csrf, "Cookie": "__Host-api_refresh=" + old},
    )
    assert response.status_code == 401
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(auth_sessions.c.revoked_at)) is not None


async def test_real_preflight_invalid_body_does_not_consume_login_context(real_http) -> None:
    client, csrf, case, _ = real_http
    response = await client.post(
        PREFIX + "login", json={"password": "PRIVATE"}, headers={"X-CSRF-Token": "invalid"}
    )
    assert response.status_code == 403 and "PRIVATE" not in response.text
    response = await client.post(
        PREFIX + "login", json={"password": "PRIVATE"}, headers={"X-CSRF-Token": csrf}
    )
    assert response.status_code == 422
    assert (await sign_in(client, csrf, case)).status_code == 200


async def test_real_access_dependency_rechecks_disable_and_temporary_restriction(
    real_http,
    identity_engine: AsyncEngine,
) -> None:
    from api_platform.infrastructure.identity_schema import users

    client, csrf, case, _ = real_http
    response = await sign_in(client, csrf, case)
    bearer = {"Authorization": "Bearer " + response.json()["data"]["access_token"]}
    async with identity_engine.begin() as connection:
        await connection.execute(
            sa.update(users)
            .where(users.c.id == case["user"])
            .values(
                must_change_password=True,
                password_expires_at=sa.func.now() + sa.text("interval '1 hour'"),
            )
        )
    response = await client.get("/test-unrestricted", headers=bearer)
    assert response.status_code == 403
    assert response.json()["data"]["error_code"] == "AUTH_PASSWORD_CHANGE_REQUIRED"
    assert (await client.get("/test-current", headers=bearer)).status_code == 200
    async with identity_engine.begin() as connection:
        await connection.execute(
            sa.update(users).where(users.c.id == case["user"]).values(status="disabled")
        )
    assert (await client.get("/test-current", headers=bearer)).status_code == 401
