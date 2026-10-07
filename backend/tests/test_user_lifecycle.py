from unittest.mock import AsyncMock

import pytest
from test_auth_http import http_case as http_case
from test_users_http import configured

from api_platform.application.identity_tokens import IdentityForbidden
from api_platform.application.identity_users import LastAdminRequired


@pytest.mark.parametrize(
    "method,suffix,payload",
    [
        ("PUT", "status", {"status": "disabled"}),
        ("PUT", "role", {"role_code": "user"}),
        ("POST", "password-reset", {}),
    ],
)
async def test_lifecycle_transport_and_last_admin_error(http_case, method, suffix, payload):
    client, service = http_case
    user = configured(service)
    service.mutation_preflight = AsyncMock()
    service.mutate_user = AsyncMock(return_value=service.create_user.return_value)
    path = f"/api/v1/users/{user.id}/{suffix}"
    headers = {"Authorization": "Bearer x"}
    response = await client.request(method, path, headers=headers, json=payload)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    service.mutate_user.side_effect = LastAdminRequired()
    response = await client.request(method, path, headers=headers, json=payload)
    assert response.status_code == 409
    assert response.json()["data"]["error_code"] == "LAST_ADMIN_REQUIRED"
    assert "synthetic-once" not in response.text
    service.mutation_preflight.side_effect = IdentityForbidden()
    response = await client.request(method, path, headers=headers, json={"password": "private"})
    assert response.status_code == 403 and "private" not in response.text


@pytest.mark.parametrize(
    "method,suffix,payload",
    [
        ("PUT", "status", {"status": True}),
        ("PUT", "status", {"status": "deleted"}),
        ("PUT", "status", {"status": "active", "auth_epoch": 9}),
        ("PUT", "role", {"role_code": "custom"}),
        ("PUT", "role", {"role_code": "user", "principal_type": "machine"}),
        ("POST", "password-reset", {"password": "private"}),
    ],
)
async def test_lifecycle_rejects_client_owned_security_fields(http_case, method, suffix, payload):
    client, service = http_case
    user = configured(service)
    service.mutation_preflight = AsyncMock()
    service.mutate_user = AsyncMock()
    response = await client.request(
        method,
        f"/api/v1/users/{user.id}/{suffix}",
        headers={"Authorization": "Bearer x"},
        json=payload,
    )
    assert response.status_code == 422 and "private" not in response.text
    service.mutate_user.assert_not_awaited()
