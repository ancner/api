from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_auth_http import http_case as http_case
from test_identity_http import configure as identity_configure

from api_platform.application.identity_management import AuditMetadata
from api_platform.application.identity_self_service import SessionMetadata
from api_platform.application.identity_tokens import IdentityForbidden


def configure(service):
    actor, meta = identity_configure(service)
    service.management_preflight = AsyncMock()
    return actor, meta


async def test_management_metadata_and_current_cookie_protection(http_case):
    client, service = http_case
    actor, _ = configure(service)
    now = datetime.now(UTC)
    service.management_sessions = AsyncMock(
        return_value=([SessionMetadata(actor.session_id, now, now, now, now, None)], 1)
    )
    service.security_audit = AsyncMock(
        return_value=(
            [
                AuditMetadata(
                    uuid4(), actor.user_id, "human", "session.revoke", uuid4(), "success", now, None
                )
            ],
            1,
        )
    )
    service.revoke_managed_session = AsyncMock()
    headers = {"Authorization": "Bearer x"}
    for path in (f"/api/v1/users/{actor.user_id}/sessions", "/api/v1/security/audit-events"):
        response = await client.get(path, headers=headers)
        assert response.status_code == 200 and response.json()["data"]["total"] == 1
        assert response.headers["cache-control"] == "no-store"
        assert not any(word in response.text for word in ("nonce", "digest", "details", "password"))
    path = f"/api/v1/users/{actor.user_id}/sessions/{actor.session_id}"
    assert (await client.delete(path, headers=headers)).status_code == 403
    service.revoke_managed_session.assert_not_awaited()
    client.cookies.set(
        "__Host-api_refresh", "synthetic-cookie", domain="platform.example.test", path="/"
    )
    response = await client.delete(path, headers={**headers, "X-CSRF-Token": "csrf"})
    assert response.status_code == 200 and "__Host-api_refresh" not in client.cookies
    assert service.revoke_managed_session.call_args.args[3:6] == (
        "synthetic-cookie",
        "csrf",
        "https://platform.example.test",
    )


@pytest.mark.parametrize("query", ["page=0", "page_size=101", "owner=x", "page=1&page=2"])
@pytest.mark.parametrize("path", ["/api/v1/security/audit-events", "/api/v1/users/{id}/sessions"])
async def test_management_pagination_is_bounded(http_case, query, path):
    client, service = http_case
    actor, _ = configure(service)
    service.security_audit = AsyncMock()
    service.management_sessions = AsyncMock()
    response = await client.get(
        path.format(id=actor.user_id) + "?" + query, headers={"Authorization": "Bearer x"}
    )
    assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
    service.security_audit.assert_not_awaited()
    service.management_sessions.assert_not_awaited()


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
async def test_audit_is_read_only_and_method_errors_private(http_case, method):
    client, service = http_case
    configure(service)
    response = await client.request(
        method, "/api/v1/security/audit-events", headers={"Authorization": "Bearer x"}
    )
    assert response.status_code == 405 and response.headers["cache-control"] == "no-store"


async def test_administrative_revoke_does_not_clear_other_session_cookie(http_case):
    client, service = http_case
    actor, _ = configure(service)
    service.revoke_managed_session = AsyncMock()
    response = await client.delete(
        f"/api/v1/users/{uuid4()}/sessions/{uuid4()}", headers={"Authorization": "Bearer x"}
    )
    assert response.status_code == 200 and "set-cookie" not in response.headers
    service.revoke_managed_session.side_effect = IdentityForbidden()
    response = await client.delete(
        f"/api/v1/users/{uuid4()}/sessions/{uuid4()}", headers={"Authorization": "Bearer x"}
    )
    assert response.status_code == 403 and response.headers["cache-control"] == "no-store"


async def test_management_permission_precedes_query_validation(http_case):
    client, service = http_case
    actor, _ = configure(service)
    service.management_preflight.side_effect = IdentityForbidden()
    for path in (
        "/api/v1/security/audit-events?page=0",
        f"/api/v1/users/{actor.user_id}/sessions?page=0",
    ):
        response = await client.get(path, headers={"Authorization": "Bearer x"})
        assert response.status_code == 403


async def test_mismatched_user_path_does_not_enter_current_cookie_flow(http_case):
    client, service = http_case
    actor, _ = configure(service)
    service.revoke_managed_session = AsyncMock(side_effect=IdentityForbidden())
    response = await client.delete(
        f"/api/v1/users/{uuid4()}/sessions/{actor.session_id}",
        headers={"Authorization": "Bearer x"},
    )
    assert response.status_code == 403 and "set-cookie" not in response.headers
    service.revoke_managed_session.assert_awaited_once()
    assert service.revoke_managed_session.call_args.args[3:6] == (None, "", "")
