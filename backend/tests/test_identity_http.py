from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_auth_http import http_case as http_case

from api_platform.application.identity_http import profile_summary
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    IdentityNotFound,
    IdentityPasswordChangeRequired,
    IdentityReauthenticationRequired,
    IssuedToken,
    TokenMetadata,
)


def configure(service):
    actor = ActorReference(uuid4(), uuid4())
    now = datetime.now(UTC)
    meta = TokenMetadata(
        uuid4(),
        actor.user_id,
        "Fixture",
        now,
        now + timedelta(days=30),
        actor.user_id,
        None,
        frozenset({"profile.read"}),
    )
    service.actor = AsyncMock(return_value=actor)
    service.profile = AsyncMock(return_value={"id": str(actor.user_id)})
    service.tokens = AsyncMock(return_value=([meta], 1))
    service.issue = AsyncMock(return_value=IssuedToken(meta, "synthetic-once-secret"))
    service.revoke = AsyncMock()
    service.reauth_preflight = AsyncMock()
    service.reauth = AsyncMock()
    return actor, meta


async def test_metadata_once_and_trusted_actor(http_case):
    client, service = http_case
    actor, meta = configure(service)
    headers = {"Authorization": "Bearer signed-access"}
    path = f"/api/v1/users/{actor.user_id}/tokens"
    created = await client.post(
        path, headers=headers, json={"name": "Fixture", "scopes": ["profile.read"]}
    )
    assert created.status_code == 201 and created.json()["code"] == 201
    assert created.json()["data"]["token"] == "synthetic-once-secret"
    service.issue.assert_awaited_once()
    assert service.issue.call_args.args[0] == actor
    listed = await client.get(path, headers=headers)
    assert listed.json()["data"]["total"] == 1
    assert "secret" not in listed.text and "digest" not in listed.text
    assert (await client.delete(path + "/" + str(meta.id), headers=headers)).status_code == 200
    for response in (created, listed):
        assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "authorization",
    ["", "Bearer", "Bearer  x", "Basic x", "Bearer x y", "Bearer x\t", "Bearer " + "x" * 8192],
)
async def test_ambiguous_bearer_rejected(http_case, authorization):
    client, service = http_case
    configure(service)
    response = await client.get("/api/v1/me", headers={"Authorization": authorization})
    assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"
    service.profile.assert_not_awaited()


@pytest.mark.parametrize(
    "query",
    ["page=0", "page_size=101", "page=true", "page=1&page=2", "owner=other", "page=" + "9" * 100],
)
async def test_strict_pagination(http_case, query):
    client, service = http_case
    actor, _ = configure(service)
    response = await client.get(
        f"/api/v1/users/{actor.user_id}/tokens?{query}", headers={"Authorization": "Bearer x"}
    )
    assert response.status_code == 422 and "other" not in response.text
    service.tokens.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [
        {"owner": "other"},
        {"expires_in_days": True},
        {"scopes": []},
        {"scopes": ["profile.read", "profile.read"]},
        {"name": " "},
    ],
)
async def test_strict_create_fields(http_case, changes):
    client, service = http_case
    actor, _ = configure(service)
    payload = {"name": "Fixture", "scopes": ["profile.read"], **changes}
    response = await client.post(
        f"/api/v1/users/{actor.user_id}/tokens", headers={"Authorization": "Bearer x"}, json=payload
    )
    assert response.status_code == 422
    service.issue.assert_not_awaited()


@pytest.mark.parametrize(
    "error,status,code",
    [
        (IdentityForbidden, 403, "AUTH_FORBIDDEN"),
        (IdentityNotFound, 404, "RESOURCE_NOT_FOUND"),
        (IdentityPasswordChangeRequired, 403, "AUTH_PASSWORD_CHANGE_REQUIRED"),
        (IdentityReauthenticationRequired, 403, "AUTH_REAUTH_REQUIRED"),
        (RuntimeError, 500, "INTERNAL_ERROR"),
    ],
)
async def test_identity_errors_are_generic(http_case, error, status, code):
    client, service = http_case
    actor, _ = configure(service)
    service.tokens.side_effect = error()
    response = await client.get(
        f"/api/v1/users/{actor.user_id}/tokens", headers={"Authorization": "Bearer x"}
    )
    assert response.status_code == status and response.json()["data"]["error_code"] == code
    assert response.headers["cache-control"] == "no-store"


async def test_reauthentication_protocol_precedes_password_validation(http_case):
    client, service = http_case
    configure(service)
    headers = {
        "Authorization": "Bearer x",
        "Cookie": "__Host-api_refresh=refresh",
        "X-CSRF-Token": "csrf",
    }
    response = await client.post(
        "/api/v1/auth/reauthenticate", headers=headers, json={"password": "synthetic-password"}
    )
    assert response.status_code == 200 and "set-cookie" not in response.headers
    service.reauth.assert_awaited_once()
    service.reauth_preflight.side_effect = IdentityPasswordChangeRequired()
    response = await client.post(
        "/api/v1/auth/reauthenticate", headers=headers, json={"unknown": "secret"}
    )
    assert response.status_code == 403 and "secret" not in response.text


def test_machine_and_temporary_profile_ranges():
    user = uuid4()
    machine = profile_summary(
        user, "human", "super_admin", frozenset({"profile.read"}), machine=True
    )
    assert machine["actions"] == ["profile.read"] and machine["ranges"] == {
        "profile.read": ["self"]
    }
    temporary = profile_summary(
        user,
        "human",
        "super_admin",
        frozenset({"profile.read", "token.issue", "profile.password.change", "session.revoke"}),
        machine=False,
        temporary=True,
    )
    assert "token.issue" not in temporary["actions"]
    assert all(scope == ["self"] for scope in temporary["ranges"].values())


@pytest.mark.parametrize(
    "role,machine,metadata_scope,payload_scope",
    [
        ("super_admin", False, "all", "all"),
        ("admin", False, "all", "self"),
        ("user", False, "self", "self"),
        ("api_user", True, "self", "self"),
        ("super_admin", True, "self", "self"),
        ("admin", True, "self", "self"),
    ],
)
def test_data_profile_ranges_match_approved_role_and_credential_boundaries(
    role, machine, metadata_scope, payload_scope
):
    allowed = frozenset({"data.read", "data.payload.read", "data.type.read", "data.submit"})
    summary = profile_summary(
        uuid4(), "machine" if machine else "human", role, allowed, machine=machine
    )
    assert summary["actions"] == sorted(allowed)
    assert summary["ranges"] == {
        "data.read": [metadata_scope],
        "data.payload.read": [payload_scope],
        "data.type.read": ["all"],
        "data.submit": ["self"],
    }


@pytest.mark.parametrize("temporary", [False, True])
def test_privileged_data_ranges_do_not_create_ungranted_or_temporary_actions(temporary):
    summary = profile_summary(
        uuid4(),
        "human",
        "super_admin",
        frozenset({"profile.read", "data.read"}),
        machine=False,
        temporary=temporary,
    )
    assert summary["actions"] == (["profile.read"] if temporary else ["data.read", "profile.read"])
    assert "data.payload.read" not in summary["ranges"]
    assert summary["ranges"]["profile.read"] == ["self"]
