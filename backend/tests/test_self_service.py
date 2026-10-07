from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_auth_http import http_case as http_case
from test_identity_http import configure

from api_platform.application.identity_self_service import SessionMetadata
from api_platform.application.identity_tokens import IdentityPasswordChangeRequired
from api_platform.domain.identity import InvalidPassword


async def test_password_protocol_and_cookie_clear_after_success(http_case):
    client, service = http_case
    configure(service)
    service.password_preflight = AsyncMock()
    service.change_password = AsyncMock()
    headers = {
        "Authorization": "Bearer signed-access",
        "Cookie": "__Host-api_refresh=refresh",
        "X-CSRF-Token": "csrf",
    }
    response = await client.put(
        "/api/v1/me/password",
        headers=headers,
        json={"current_password": "current-secret", "new_password": "new-password-long-enough"},
    )
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert all("Max-Age=0" in value for value in response.headers.get_list("set-cookie"))
    service.change_password.assert_awaited_once()
    service.change_password.side_effect = InvalidPassword()
    response = await client.put(
        "/api/v1/me/password",
        headers=headers,
        json={"current_password": "current-secret", "new_password": "new-password-long-enough"},
    )
    assert (
        response.status_code == 422
        and "set-cookie" not in response.headers
        and "secret" not in response.text
    )


@pytest.mark.parametrize(
    "change,status", [("origin", 403), ("cookie", 401), ("csrf", 403), ("body", 422)]
)
async def test_password_protocol_rejection(http_case, change, status):
    client, service = http_case
    configure(service)
    service.password_preflight = AsyncMock()
    service.change_password = AsyncMock()
    headers = {
        "Authorization": "Bearer signed-access",
        "Cookie": "__Host-api_refresh=refresh",
        "X-CSRF-Token": "csrf",
    }
    payload = {"current_password": "current-secret", "new_password": "new-password-long-enough"}
    if change == "origin":
        headers["Origin"] = "https://wrong.example.test"
    if change == "cookie":
        headers.pop("Cookie")
    if change == "csrf":
        headers.pop("X-CSRF-Token")
    if change == "body":
        payload["owner"] = "other"
    response = await client.put("/api/v1/me/password", headers=headers, json=payload)
    assert response.status_code == status and response.headers["cache-control"] == "no-store"
    service.change_password.assert_not_awaited()


async def test_session_metadata_and_current_revocation_csrf(http_case):
    client, service = http_case
    actor, _ = configure(service)
    now = datetime.now(UTC)
    service.sessions = AsyncMock(
        return_value=(
            [
                SessionMetadata(
                    actor.session_id,
                    now,
                    now,
                    now + timedelta(hours=24),
                    now + timedelta(days=7),
                    None,
                )
            ],
            1,
        )
    )
    service.revoke_session = AsyncMock()
    bearer = {"Authorization": "Bearer x"}
    response = await client.get("/api/v1/me/sessions", headers=bearer)
    item = response.json()["data"]["items"][0]
    assert (
        item["is_current"] and "csrf_nonce" not in response.text and "digest" not in response.text
    )
    response = await client.delete("/api/v1/me/sessions/" + str(actor.session_id), headers=bearer)
    assert response.status_code == 403
    service.revoke_session.assert_not_awaited()
    response = await client.delete("/api/v1/me/sessions/" + str(uuid4()), headers=bearer)
    assert response.status_code == 200 and "set-cookie" not in response.headers
    response = await client.delete(
        "/api/v1/me/sessions/" + str(actor.session_id),
        headers={**bearer, "X-CSRF-Token": "csrf", "Cookie": "__Host-api_refresh=refresh"},
    )
    assert response.status_code == 200 and "Max-Age=0" in response.headers["set-cookie"]


@pytest.mark.parametrize("query", ["page=0", "page_size=101", "page=1&page=2", "owner=other"])
async def test_session_pagination_strict(http_case, query):
    client, service = http_case
    configure(service)
    service.sessions = AsyncMock()
    response = await client.get(
        "/api/v1/me/sessions?" + query, headers={"Authorization": "Bearer x"}
    )
    assert response.status_code == 422
    service.sessions.assert_not_awaited()


async def test_temporary_session_error_and_method_error_are_private(http_case):
    client, service = http_case
    configure(service)
    service.sessions = AsyncMock(side_effect=IdentityPasswordChangeRequired())
    response = await client.get("/api/v1/me/sessions", headers={"Authorization": "Bearer x"})
    assert (
        response.status_code == 403
        and response.json()["data"]["error_code"] == "AUTH_PASSWORD_CHANGE_REQUIRED"
    )
    response = await client.post("/api/v1/me/password", json={})
    assert response.status_code == 405 and response.headers["cache-control"] == "no-store"
