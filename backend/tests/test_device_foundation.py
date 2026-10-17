"""Device bindings protect old management paths even while new routes remain disabled."""

from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from test_auth_http import http_case as http_case
from test_users_http import configured

from api_platform.application.identity_http import profile_summary
from api_platform.application.identity_sessions import SessionUser
from api_platform.application.identity_tokens import IdentityForbidden, TokenUser, _scope
from api_platform.application.identity_users import DevicePrincipalManaged
from api_platform.bootstrap.app import create_app


@pytest.mark.parametrize("role", ["super_admin", "admin", "user"])
@pytest.mark.parametrize("action", ["token.issue", "token.revoke"])
@pytest.mark.parametrize("granted", [False, True])
def test_bound_token_writes_require_super_admin_and_device_permission(role, action, granted):
    actor = TokenUser(
        SessionUser(uuid4(), "human", "active", 1, False, None),
        role,
        frozenset({"device.manage"}) if granted else frozenset(),
        frozenset(),
    )
    target = TokenUser(
        SessionUser(uuid4(), "machine", "active", 1, False, None),
        "api_user",
        frozenset(),
        frozenset(),
        True,
    )
    if role == "super_admin" and granted:
        _scope(actor, target, action)
    else:
        with pytest.raises(IdentityForbidden):
            _scope(actor, target, action)
    if role in {"super_admin", "admin"}:
        _scope(actor, replace(target, device_managed=False), action)
        _scope(actor, target, "token.read")


@pytest.mark.parametrize("role", ["super_admin", "admin", "api_user"])
@pytest.mark.parametrize("enabled", [False, True])
def test_device_profile_ranges_hidden_until_assembled_and_never_machine(role, enabled):
    result = profile_summary(
        uuid4(),
        "machine" if role == "api_user" else "human",
        role,
        frozenset({"profile.read", "device.read", "device.manage"}),
        machine=role == "api_user",
        devices_enabled=enabled,
    )
    visible = enabled and role == "super_admin"
    assert ("device.manage" in result["actions"]) is visible
    assert ("device.read" in result["actions"]) is visible
    if visible:
        assert result["ranges"]["device.manage"] == ["all"]
    temporary = profile_summary(
        uuid4(),
        "human",
        "super_admin",
        frozenset({"device.read", "device.manage"}),
        machine=False,
        devices_enabled=True,
        temporary=True,
    )
    assert temporary["actions"] == []


async def test_device_switch_defaults_off_and_registers_only_when_enabled(settings):
    assert settings.devices_enabled is False
    for enabled, expected in [(False, 404), (True, 503)]:
        app = create_app(settings.model_copy(update={"devices_enabled": enabled}))
        async with AsyncClient(
            transport=ASGITransport(app), base_url="https://unit.test"
        ) as client:
            response = await client.get("/api/v1/devices")
        assert response.status_code == expected
        assert response.headers["cache-control"] == "no-store"


async def test_device_metadata_and_generic_lifecycle_error_mapping(http_case):
    client, service = http_case
    user = configured(service)
    service.user.return_value = replace(user, device_managed=True)
    headers = {"Authorization": "Bearer synthetic-only"}
    path = f"/api/v1/users/{user.id}"
    assert (await client.get(path, headers=headers)).json()["data"]["device_managed"] is True
    service.mutation_preflight = AsyncMock(side_effect=DevicePrincipalManaged())
    response = await client.put(path + "/status", headers=headers, json={"status": "disabled"})
    assert response.status_code == 409
    assert response.json()["data"]["error_code"] == "DEVICE_PRINCIPAL_MANAGED"
    assert response.headers["cache-control"] == "no-store"
