from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_auth_http import http_case as http_case
from test_identity_http import configure

from api_platform.application.identity_tokens import IdentityForbidden
from api_platform.application.identity_users import (
    CreatedUser,
    IdentityConflict,
    InvalidUserRequest,
    UserMetadata,
)


def configured(service):
    actor, _ = configure(service)
    now = datetime.now(UTC)
    user = UserMetadata(
        uuid4(), "fixture_user", "Fixture", "human", "user", "active", True, now, now
    )
    service.create_user = AsyncMock(return_value=CreatedUser(user, "synthetic-once-password", now))
    service.create_user_preflight = AsyncMock()
    service.user = AsyncMock(return_value=user)
    service.users = AsyncMock(return_value=([user], 1))
    service.roles = AsyncMock(return_value=[{"code": "user", "assignable": True}])
    return user


async def test_user_http_once_metadata_and_pagination(http_case):
    client, service = http_case
    user = configured(service)
    headers = {"Authorization": "Bearer x"}
    response = await client.post(
        "/api/v1/users",
        headers=headers,
        json={"username": "fixture_user", "display_name": "Fixture", "role_code": "user"},
    )
    assert response.status_code == 201 and response.json()["code"] == 201
    assert response.json()["data"]["temporary_password"] == "synthetic-once-password"
    assert response.headers["cache-control"] == "no-store"
    for path in ("/api/v1/users", "/api/v1/users/" + str(user.id), "/api/v1/roles"):
        response = await client.get(path, headers=headers)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert "synthetic-once" not in response.text and "hash" not in response.text
    service.create_user.assert_awaited_once()


@pytest.mark.parametrize(
    "extra",
    [
        {"password": "secret"},
        {"status": "active"},
        {"owner": "other"},
        {"principal_type": "machine"},
        {"device_managed": True},
        {"role_code": True},
    ],
)
async def test_creation_input_is_strict(http_case, extra):
    client, service = http_case
    configured(service)
    response = await client.post(
        "/api/v1/users",
        headers={"Authorization": "Bearer x"},
        json={"username": "fixture_user", "display_name": "Fixture", "role_code": "user", **extra},
    )
    assert response.status_code == 422 and "secret" not in response.text
    service.create_user.assert_not_awaited()


@pytest.mark.parametrize(
    "error,status,code",
    [
        (IdentityConflict, 409, "IDENTITY_CONFLICT"),
        (InvalidUserRequest, 422, "VALIDATION_FAILED"),
        (RuntimeError, 500, "INTERNAL_ERROR"),
    ],
)
async def test_user_errors_are_generic(http_case, error, status, code):
    client, service = http_case
    configured(service)
    service.create_user.side_effect = error()
    response = await client.post(
        "/api/v1/users",
        headers={"Authorization": "Bearer x"},
        json={"username": "fixture_user", "display_name": "Fixture", "role_code": "user"},
    )
    assert response.status_code == status and response.json()["data"]["error_code"] == code
    assert response.headers["cache-control"] == "no-store" and "set-cookie" not in response.headers


@pytest.mark.parametrize(
    "path", ["/api/v1/users", "/api/v1/roles", "/api/v1/users/" + str(uuid4())]
)
async def test_credentials_required_and_private_errors(http_case, path):
    client, service = http_case
    configured(service)
    response = await client.get(path)
    assert response.status_code == 401 and response.headers["cache-control"] == "no-store"


async def test_machine_creation_has_no_temporary_password(http_case):
    from dataclasses import replace

    client, service = http_case
    user = configured(service)
    service.create_user.return_value = CreatedUser(
        replace(user, principal_type="machine", role_code="api_user", must_change_password=False),
        None,
        None,
    )
    response = await client.post(
        "/api/v1/users",
        headers={"Authorization": "Bearer x"},
        json={"username": "fixture_machine", "display_name": "Fixture", "role_code": "api_user"},
    )
    assert response.status_code == 201 and "password" not in response.json()["data"]
    assert "temporary_password" not in response.json()["data"]


async def test_creation_permission_precedes_field_validation(http_case):
    client, service = http_case
    configured(service)
    service.create_user_preflight.side_effect = IdentityForbidden()
    response = await client.post(
        "/api/v1/users", headers={"Authorization": "Bearer x"}, json={"password": "private"}
    )
    assert response.status_code == 403 and "private" not in response.text
    service.create_user.assert_not_awaited()
