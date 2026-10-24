from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import Depends
from httpx import ASGITransport, AsyncClient
from pydantic import SecretBytes

from api_platform.application.identity_login import PreloginContext
from api_platform.application.identity_sessions import (
    AuthenticationCsrfFailed,
    AuthenticationFailed,
    AuthenticationLimiterUnavailable,
    AuthenticationRateLimited,
    AuthenticationServiceBusy,
    SessionTokens,
    SessionUser,
)
from api_platform.bootstrap.app import create_app
from api_platform.bootstrap.auth_operations import ComposedAuthOperations
from api_platform.bootstrap.resources import Resources
from api_platform.bootstrap.settings import Settings
from api_platform.presentation.auth import require_access_user

ORIGIN = "https://platform.example.test"
PREFIX = "/api/v1/auth/"


@pytest.fixture
async def http_case(settings: Settings):
    @asynccontextmanager
    async def resources(_: Settings) -> AsyncIterator[Resources]:
        yield cast(Resources, object())

    app = create_app(settings, resource_factory=resources)
    tokens = SessionTokens(
        "signed-access",
        "opaque-refresh",
        uuid4(),
        datetime.now(UTC) + timedelta(seconds=100),
        False,
    )
    service = Mock(
        allowed_origins=(ORIGIN,),
        development_cookie_insecure=False,
        context=AsyncMock(return_value=PreloginContext("prelogin", "csrf")),
        preflight=AsyncMock(),
        login=AsyncMock(return_value=(tokens, "csrf")),
        refresh=AsyncMock(return_value=tokens),
        logout=AsyncMock(),
        authenticate=AsyncMock(),
    )

    @app.get("/test-protected")
    async def protected(user: Annotated[SessionUser, Depends(require_access_user)]):
        return {"id": str(user.id)}

    async with app.router.lifespan_context(app):
        app.state.authentication = service
        async with AsyncClient(
            transport=ASGITransport(app), base_url=ORIGIN, headers={"Origin": ORIGIN}
        ) as client:
            yield client, service


async def test_cookie_login_refresh_logout_contract(http_case) -> None:
    client, service = http_case
    context = await client.post(PREFIX + "context", json={}, headers={"X-CSRF-Bootstrap": "1"})
    assert context.status_code == 200 and context.json()["data"]["csrf_token"] == "csrf"
    cookie = context.headers["set-cookie"]
    assert "__Host-api_prelogin=" in cookie and "Max-Age=300" in cookie
    for flag in ("Secure", "HttpOnly", "SameSite=strict", "Path=/"):
        assert flag in cookie
    assert "Domain=" not in cookie and "prelogin" not in context.text
    result = await client.post(
        PREFIX + "login",
        json={"username": "username", "password": "secret"},
        headers={"X-CSRF-Token": "csrf"},
    )
    assert result.status_code == 200
    assert result.json()["data"]["access_token"] == "signed-access"
    assert "opaque-refresh" not in result.text
    assert "__Host-api_refresh" in client.cookies and "__Host-api_prelogin" not in client.cookies
    refresh_cookie = result.headers.get_list("set-cookie")[0]
    assert "Max-Age=99" in refresh_cookie or "Max-Age=100" in refresh_cookie
    result = await client.post(PREFIX + "refresh", json={}, headers={"X-CSRF-Token": "csrf"})
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    result = await client.post(PREFIX + "logout", json={}, headers={"X-CSRF-Token": "csrf"})
    assert result.status_code == 200 and not list(client.cookies)
    service.logout.assert_awaited_once()


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "null"},
        {"Origin": "https://evil.test"},
        {"X-CSRF-Bootstrap": "0"},
        [("Origin", ORIGIN), ("Origin", ORIGIN), ("X-CSRF-Bootstrap", "1")],
    ],
)
async def test_bootstrap_source_refused_before_operations(http_case, headers) -> None:
    client, service = http_case
    response = await client.post(PREFIX + "context", content=b"{}", headers=headers)
    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"
    service.context.assert_not_awaited()


@pytest.mark.parametrize(
    "payload",
    [
        b'{"username":"username","password":"PRIVATE","extra":1}',
        b'{"username":"username","password":"PRIVATE","password":"SECOND"}',
        b'{"username":1,"password":"PRIVATE"}',
        b'{"username":NaN}',
        b"[]",
        b"{",
    ],
)
async def test_strict_json_validation_after_csrf_without_echo(http_case, payload) -> None:
    client, service = http_case
    client.cookies.set("__Host-api_prelogin", "prelogin")
    response = await client.post(
        PREFIX + "login",
        content=payload,
        headers={"Content-Type": "application/json", "X-CSRF-Token": "csrf"},
    )
    assert response.status_code == 422 and "PRIVATE" not in response.text
    service.preflight.assert_awaited_once()
    service.login.assert_not_awaited()
    service.preflight.side_effect = AuthenticationCsrfFailed
    response = await client.post(
        PREFIX + "login",
        content=payload,
        headers={"Content-Type": "application/json", "X-CSRF-Token": "bad"},
    )
    assert response.status_code == 403


async def test_chunked_body_limit_and_invalid_length(http_case) -> None:
    client, service = http_case

    async def chunks():
        yield b" " * 8192
        yield b" " * 8193

    response = await client.post(
        PREFIX + "context",
        content=chunks(),
        headers={"Content-Type": "application/json", "X-CSRF-Bootstrap": "1"},
    )
    assert response.status_code == 413
    response = await client.post(
        PREFIX + "context",
        content=b"{}",
        headers={
            "Content-Type": "application/json",
            "Content-Length": "9" * 5000,
            "X-CSRF-Bootstrap": "1",
        },
    )
    assert response.status_code == 413
    service.context.assert_not_awaited()


@pytest.mark.parametrize(
    "error,status,code",
    [
        (AuthenticationFailed, 401, "AUTH_INVALID"),
        (AuthenticationCsrfFailed, 403, "AUTH_CSRF_INVALID"),
        (AuthenticationRateLimited, 429, "RATE_LIMITED"),
        (AuthenticationLimiterUnavailable, 503, "AUTH_UNAVAILABLE"),
        (AuthenticationServiceBusy, 503, "SERVICE_BUSY"),
    ],
)
async def test_generic_errors_no_store_cookie_clear_and_retry(
    http_case, error, status, code
) -> None:
    client, service = http_case
    client.cookies.set("__Host-api_refresh", "opaque")
    service.context.side_effect = error
    response = await client.post(PREFIX + "context", json={}, headers={"X-CSRF-Bootstrap": "1"})
    assert response.status_code == status
    assert response.json()["data"] == {"error_code": code}
    assert response.headers["cache-control"] == "no-store"
    if status == 401:
        assert response.headers["www-authenticate"] == "Bearer"
        assert "Max-Age=0" in response.headers["set-cookie"]
    elif status == 429:
        assert int(response.headers["retry-after"]) > 0
    else:
        assert "set-cookie" not in response.headers


async def test_duplicate_cookie_and_mixed_authorization_rejected(http_case) -> None:
    client, service = http_case
    for headers in (
        {"Cookie": "__Host-api_refresh=one; __Host-api_refresh=two"},
        {"Authorization": "Bearer token"},
    ):
        response = await client.post(
            PREFIX + "context", json={}, headers={"X-CSRF-Bootstrap": "1", **headers}
        )
        assert response.status_code == 401
    service.context.assert_not_awaited()


async def test_development_cookie_names_do_not_fall_back(http_case) -> None:
    client, service = http_case
    service.development_cookie_insecure = True
    client.cookies.set("__Host-api_refresh", "wrong-mode")
    response = await client.post(PREFIX + "context", json={}, headers={"X-CSRF-Bootstrap": "1"})
    service.context.assert_awaited_once_with(None, ORIGIN)
    assert "api_prelogin=" in response.headers["set-cookie"]
    assert "Secure" not in response.headers["set-cookie"]


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer  token"},
        {"Authorization": "Basic token"},
        {"Authorization": "Bearer " + "a" * 8192},
        [("Authorization", "Bearer a"), ("Authorization", "Bearer b")],
    ],
)
async def test_access_dependency_rejects_ambiguous_header(http_case, headers) -> None:
    client, service = http_case
    response = await client.get("/test-protected", headers=headers)
    assert response.status_code == 401
    service.authenticate.assert_not_awaited()


async def test_access_dependency_always_calls_current_state_check(http_case) -> None:
    client, service = http_case
    service.authenticate.return_value = SessionUser(uuid4(), "human", "active", 1, False, None)
    for _ in range(2):
        response = await client.get("/test-protected", headers={"Authorization": "Bearer access"})
        assert response.status_code == 200
    assert service.authenticate.await_count == 2
    service.authenticate.side_effect = AuthenticationFailed
    response = await client.get("/test-protected", headers={"Authorization": "Bearer access"})
    assert response.status_code == 401


async def test_auth_method_error_and_unhandled_failure_are_not_cacheable(http_case) -> None:
    client, service = http_case
    response = await client.get(PREFIX + "context")
    assert response.status_code == 405 and response.headers["cache-control"] == "no-store"
    service.context.side_effect = RuntimeError("PRIVATE")
    response = await client.post(PREFIX + "context", json={}, headers={"X-CSRF-Bootstrap": "1"})
    assert response.status_code == 500 and "PRIVATE" not in response.text
    assert response.headers["cache-control"] == "no-store"


async def test_refresh_preflight_rate_limit_precedes_database_lookup() -> None:
    resources = Mock(identity=Mock(allowed_origins=(ORIGIN,), csrf_key=SecretBytes(b"k" * 32)))
    service = ComposedAuthOperations(resources)
    service._refresh_limiter = Mock(check_ip=AsyncMock(side_effect=AuthenticationRateLimited))
    with pytest.raises(AuthenticationRateLimited):
        await service.preflight("refresh", "not-parsed", "csrf", ORIGIN, "127.0.0.1")
    resources.session_work.assert_not_called()


async def test_shared_transport_is_explicit_and_never_reads_or_changes_cookies(http_case):
    client, service = http_case
    origin = "http://platform.example.test"
    service.allowed_origins = (origin,)
    service.for_origin.return_value = service
    app = client._transport.app

    async def scoped(scope, receive, send):
        scope = dict(scope)
        scope["api_platform.request_host"] = True
        scope["api_platform.verified_origin"] = origin
        await app(scope, receive, send)

    client._transport = ASGITransport(scoped)
    client.headers.update({"Origin": origin, "X-Session-Transport": "shared"})
    service.context.return_value = PreloginContext("p" * 43, "c" * 43)
    service.login.return_value = (
        SessionTokens(
            "synthetic-access",
            "rfr1.00000000-0000-4000-8000-000000000001." + "a" * 43,
            uuid4(),
            datetime.now(UTC) + timedelta(hours=1),
            False,
        ),
        "c" * 43,
    )
    client.cookies.set("__Host-api_refresh", "must-not-be-consumed")
    response = await client.post(PREFIX + "context", json={}, headers={"X-CSRF-Bootstrap": "1"})
    assert response.status_code == 200
    assert response.json()["data"]["prelogin_token"] == "p" * 43
    assert not response.headers.get_list("set-cookie")
    service.context.assert_awaited_once_with(None, origin)
    response = await client.post(
        PREFIX + "login",
        json={"username": "synthetic", "password": "synthetic"},
        headers={"X-Prelogin-Token": "p" * 43, "X-CSRF-Token": "c" * 43},
    )
    assert response.status_code == 200
    assert response.json()["data"]["transport"] == "shared"
    assert response.json()["data"]["refresh_token"].startswith("rfr1.")
    assert "refresh_expires_at" in response.json()["data"]
    assert not response.headers.get_list("set-cookie")
    service.login.side_effect = AuthenticationFailed
    response = await client.post(
        PREFIX + "login",
        json={"username": "synthetic", "password": "synthetic"},
        headers={"X-Prelogin-Token": "p" * 43, "X-CSRF-Token": "c" * 43},
    )
    assert response.status_code == 401
    assert not response.headers.get_list("set-cookie")
    client.headers.pop("X-Session-Transport")
    response = await client.post(PREFIX + "context", json={}, headers={"X-CSRF-Bootstrap": "1"})
    assert response.status_code == 400


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Session-Transport": "shared"},
        {"X-Refresh-Token": "synthetic"},
        {"X-Prelogin-Token": "synthetic"},
        [("X-Session-Transport", "cookie"), ("X-Session-Transport", "cookie")],
    ],
)
async def test_old_cookie_mode_refuses_shared_secret_sources(http_case, headers):
    client, service = http_case
    response = await client.post(PREFIX + "context", json={}, headers=headers)
    assert response.status_code == 400
    assert not response.headers.get_list("set-cookie")
    service.context.assert_not_awaited()
