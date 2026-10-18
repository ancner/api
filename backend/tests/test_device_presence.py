"""Presence transport and transaction failures without external services."""

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_auth_http import http_case as http_case

from api_platform.application.device_presence import (
    HeartbeatActor,
    PresenceSnapshot,
    heartbeat,
)
from api_platform.application.identity_sessions import (
    AuthenticationFailed,
    AuthenticationLimiterUnavailable,
    AuthenticationRateLimited,
    SessionUser,
)
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    IdentityNotFound,
    StoredToken,
    TokenMetadata,
    TokenUser,
)
from api_platform.domain.device_presence import PresenceObservation
from api_platform.infrastructure.token_security import CredentialTokenSecurity
from api_platform.presentation.device_presence import router


@pytest.fixture
async def presence_http(http_case):
    client, _ = http_case
    app = client._transport.app
    app.include_router(router)
    secret = CredentialTokenSecurity().new()
    actor = HeartbeatActor(uuid4(), secret)
    now = datetime.now(UTC)
    service = SimpleNamespace(
        machine=AsyncMock(return_value=actor),
        human=AsyncMock(return_value=ActorReference(uuid4(), uuid4())),
        heartbeat=AsyncMock(return_value=now),
        snapshot=AsyncMock(
            return_value=PresenceSnapshot(
                [(actor.user_id, PresenceObservation("unreported", None))], now
            )
        ),
        heartbeat_interval_seconds=60,
        offline_after_seconds=180,
    )
    app.state.device_presence = service
    yield client, service, actor


async def test_exact_heartbeat_and_snapshot_contract_no_store(presence_http):
    client, service, actor = presence_http
    headers = {"Authorization": "Bearer fixture"}
    response = await client.post("/api/v1/device-heartbeats", headers=headers, json={})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"]
    assert response.json()["data"] == dict(
        device_id=str(actor.user_id),
        last_heartbeat_at=service.heartbeat.return_value.isoformat(),
        heartbeat_interval_seconds=60,
        offline_after_seconds=180,
    )
    response = await client.get(
        "/api/v1/device-presence", headers=headers, params={"device_id": str(actor.user_id)}
    )
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json()["data"]["items"] == [
        dict(device_id=str(actor.user_id), state="unreported", last_heartbeat_at=None, reason=None)
    ]


@pytest.mark.parametrize(
    "query,content,content_type,status",
    [
        ("?device_id=x", "{}", "application/json", 422),
        ("", '{"device_id":"x"}', "application/json", 422),
        ("", '{"x":1,"x":2}', "application/json", 422),
        ("", "[]", "application/json", 422),
        ("", "{", "application/json", 422),
        ("", "{}", "text/plain", 415),
        ("", "x" * 16385, "application/json", 413),
    ],
)
async def test_heartbeat_strict_empty_json(presence_http, query, content, content_type, status):
    client, service, _ = presence_http
    response = await client.post(
        "/api/v1/device-heartbeats" + query,
        content=content,
        headers={"Authorization": "Bearer fixture", "Content-Type": content_type},
    )
    assert response.status_code == status and response.headers["cache-control"] == "no-store"
    service.heartbeat.assert_not_awaited()


@pytest.mark.parametrize(
    "query,content",
    [
        ("", b""),
        ("?other=1", b""),
        ("?device_id=invalid", b""),
        ("?device_id=00000000-0000-1000-8000-000000000001", b""),
        ("?device_id={id}&device_id={id}", b""),
        ("?device_id={id}&other=1", b""),
        ("?device_id={id}", b"{}"),
        ("?" + "&".join("device_id=" + str(uuid4()) for _ in range(21)), b""),
    ],
)
async def test_presence_bounded_distinct_ids_and_no_body(presence_http, query, content):
    client, service, actor = presence_http
    response = await client.request(
        "GET",
        "/api/v1/device-presence" + query.format(id=actor.user_id),
        content=content,
        headers={"Authorization": "Bearer fixture"},
    )
    assert response.status_code == 422
    service.snapshot.assert_not_awaited()


@pytest.mark.parametrize(
    "error,status",
    [
        (AuthenticationFailed, 401),
        (IdentityForbidden, 403),
        (IdentityNotFound, 404),
        (AuthenticationLimiterUnavailable, 503),
        (AuthenticationRateLimited, 429),
    ],
)
async def test_presence_controlled_errors_are_not_offline(presence_http, error, status):
    client, service, actor = presence_http
    service.snapshot.side_effect = error()
    response = await client.get(
        "/api/v1/device-presence",
        params={"device_id": str(actor.user_id)},
        headers={"Authorization": "Bearer fixture"},
    )
    assert response.status_code == status and response.headers["cache-control"] == "no-store"
    assert "state" not in response.text
    if status == 429:
        assert response.headers["retry-after"]


def heartbeat_case():
    security = CredentialTokenSecurity()
    secret = security.new()
    actor = HeartbeatActor(uuid4(), secret)
    now = datetime.now(UTC)
    user = TokenUser(
        SessionUser(actor.user_id, "machine", "active", 3, False, None),
        "api_user",
        frozenset({"device.heartbeat"}),
        frozenset({"device.heartbeat"}),
        True,
    )
    stored = StoredToken(
        TokenMetadata(
            secret.id,
            actor.user_id,
            "test",
            now - timedelta(seconds=1),
            now + timedelta(days=1),
            uuid4(),
            None,
            frozenset({"device.heartbeat"}),
        ),
        secret.digest,
    )
    repo = SimpleNamespace(
        identity=AsyncMock(return_value=(user, stored)),
        now=AsyncMock(return_value=now),
        heartbeat=AsyncMock(return_value=now),
    )
    work = SimpleNamespace(presence=repo, commit=AsyncMock())

    @asynccontextmanager
    async def factory():
        yield work

    return security, actor, user, stored, now, work, factory


@pytest.mark.parametrize(
    "change,error",
    [
        ("disabled", AuthenticationFailed),
        ("revoked", AuthenticationFailed),
        ("expired", AuthenticationFailed),
        ("future", AuthenticationFailed),
        ("digest", AuthenticationFailed),
        ("owner", AuthenticationFailed),
        ("unbound", IdentityForbidden),
        ("human", IdentityForbidden),
        ("role", IdentityForbidden),
        ("scope", IdentityForbidden),
        ("permission", IdentityForbidden),
        ("machine_permission", IdentityForbidden),
    ],
)
async def test_heartbeat_rechecks_every_mutable_auth_fact(change, error):
    security, actor, user, token, now, work, factory = heartbeat_case()
    if change == "disabled":
        user = replace(user, state=replace(user.state, status="disabled"))
    elif change == "revoked":
        token = replace(token, metadata=replace(token.metadata, revoked_at=now))
    elif change == "expired":
        token = replace(token, metadata=replace(token.metadata, expires_at=now))
    elif change == "future":
        token = replace(
            token, metadata=replace(token.metadata, created_at=now + timedelta(seconds=1))
        )
    elif change == "digest":
        token = replace(token, digest=b"wrong")
    elif change == "owner":
        token = replace(token, metadata=replace(token.metadata, user_id=uuid4()))
    elif change == "unbound":
        user = replace(user, device_managed=False)
    elif change == "human":
        user = replace(user, state=replace(user.state, principal_type="human"))
    elif change == "role":
        user = replace(user, role="user")
    elif change == "scope":
        token = replace(token, metadata=replace(token.metadata, scopes=frozenset()))
    elif change == "permission":
        user = replace(user, permissions=frozenset())
    else:
        user = replace(user, machine_permissions=frozenset())
    work.presence.identity.return_value = (user, token)
    with pytest.raises(error):
        await heartbeat(factory, security, actor)
    work.commit.assert_not_awaited()
    work.presence.heartbeat.assert_not_awaited()


async def test_success_commits_once_with_current_epoch_and_database_time():
    security, actor, _, _, now, work, factory = heartbeat_case()
    assert await heartbeat(factory, security, actor) == now
    work.presence.heartbeat.assert_awaited_once_with(actor.user_id, 3, now)
    work.commit.assert_awaited_once()


async def test_presence_requires_real_identity_resources(settings):
    from api_platform.bootstrap.app import create_app

    @asynccontextmanager
    async def missing(_):
        yield SimpleNamespace(identity=None)

    app = create_app(
        settings.model_copy(update={"devices_enabled": True, "device_presence_enabled": True}),
        resource_factory=missing,
    )
    with pytest.raises(RuntimeError, match="requires identity resources"):
        async with app.router.lifespan_context(app):
            pytest.fail("Presence must not start without identity resources")


async def test_heartbeat_commit_failure_never_returns_success():
    security, actor, _, _, _, work, factory = heartbeat_case()
    work.commit.side_effect = OSError()
    with pytest.raises(OSError):
        await heartbeat(factory, security, actor)
    work.commit.assert_awaited_once()
