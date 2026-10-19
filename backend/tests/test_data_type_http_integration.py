"""Real HTTP + PostgreSQL + Redis credential composition for data-type operations."""

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from test_auth_http_integration import real_http as real_http
from test_auth_http_integration import sign_in
from test_data_foundation import keys
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case

from api_platform.bootstrap.data_operations import ComposedDataTypeOperations
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer
from api_platform.infrastructure.data_keys import register_bindings
from api_platform.infrastructure.identity_schema import api_tokens
from api_platform.infrastructure.token_limiter import RedisTokenLimiter
from api_platform.presentation.data_types import router

pytestmark = pytest.mark.integration


async def prepare(real_http):
    client, csrf, case, app = real_http
    async with case["factory"]() as session, session.begin():
        await register_bindings(session, keys())
    resources = replace(app.state.resources, data=AeadDataProtector(keys(), JcsCanonicalizer()))
    app.state.data_types = ComposedDataTypeOperations(resources)
    app.include_router(router)
    response = await sign_in(client, csrf, case)
    assert response.status_code == 200
    headers = {
        "Authorization": "Bearer " + response.json()["data"]["access_token"],
        "X-CSRF-Token": response.json()["data"]["csrf_token"],
    }
    return client, case, headers


async def test_real_credential_reauthentication_type_freeze_and_public_summary(real_http):
    client, case, headers = await prepare(real_http)
    payload = {
        "code": "accounts",
        "name": "Accounts",
        "definition": {"mode": "content", "scope": "owner"},
    }
    response = await client.post("/api/v1/data-types", headers=headers, json=payload)
    assert (
        response.status_code == 403
        and response.json()["data"]["error_code"] == "AUTH_REAUTH_REQUIRED"
    )
    assert (
        await client.post(
            "/api/v1/auth/reauthenticate", headers=headers, json={"password": case["password"]}
        )
    ).status_code == 200
    response = await client.post("/api/v1/data-types", headers=headers, json=payload)
    assert response.status_code == 201
    identifier = response.json()["data"]["id"]
    response = await client.put(
        f"/api/v1/data-types/{identifier}/status",
        headers=headers,
        json={"status": "active", "expected_revision": 1},
    )
    assert response.status_code == 200 and response.json()["data"]["frozen_at"]
    assert "dedup_key_id" not in response.json()["data"]
    assert "set-cookie" not in response.headers and response.headers["cache-control"] == "no-store"
    response = await client.put(
        f"/api/v1/data-types/{identifier}/definition",
        headers=headers,
        json={"expected_revision": 2, "definition": {"mode": "content", "scope": "type"}},
    )
    assert response.status_code == 409
    assert (await client.get("/api/v1/data-types?page=2", headers=headers)).json()["data"] == {
        "items": [],
        "total": 1,
        "page": 2,
        "page_size": 20,
    }
    issued = await client.post(
        f"/api/v1/users/{case['user']}/tokens",
        headers=headers,
        json={"name": "Type contract", "scopes": ["data.type.read"]},
    )
    assert issued.status_code == 201
    credential = issued.json()["data"]
    machine_headers = {"Authorization": "Bearer " + credential["token"]}
    try:
        assert (await client.get("/api/v1/data-types", headers=machine_headers)).status_code == 200
        assert (
            await client.get("/api/v1/data-types/" + identifier, headers=machine_headers)
        ).status_code == 200
    finally:
        await case["redis"].delete(RedisTokenLimiter.key(UUID(credential["id"])))


async def test_explicit_api_scope_safe_catalogue_and_live_revocation(real_http):
    client, case, headers = await prepare(real_http)
    limited_ids = []
    try:
        for scope, expected in (("profile.read", 403), ("data.type.read", 200)):
            issued = await client.post(
                f"/api/v1/users/{case['user']}/tokens",
                headers=headers,
                json={"name": "Type scope fixture", "scopes": [scope]},
            )
            assert issued.status_code == 201
            token = issued.json()["data"]
            token_id = UUID(token["id"])
            limited_ids.append(token_id)
            api_headers = {"Authorization": "Bearer " + token["token"]}
            response = await client.get("/api/v1/data-types", headers=api_headers)
            assert response.status_code == expected
            if expected == 403:
                assert (
                    await client.get(f"/api/v1/data-types/{uuid4()}", headers=api_headers)
                ).status_code == 403
            assert "set-cookie" not in response.headers
            denied = await client.post(
                "/api/v1/data-types",
                headers=api_headers,
                json={
                    "code": "accounts",
                    "name": "Accounts",
                    "definition": {"mode": "content", "scope": "owner"},
                },
            )
            assert denied.status_code == 403
            from datetime import UTC, datetime

            async with case["factory"]() as session, session.begin():
                await session.execute(
                    api_tokens.update()
                    .where(api_tokens.c.id == token_id)
                    .values(revoked_at=datetime.now(UTC))
                )
            assert (await client.get("/api/v1/data-types", headers=api_headers)).status_code == 401
    finally:
        if limited_ids:
            await case["redis"].delete(*(RedisTokenLimiter.key(value) for value in limited_ids))
