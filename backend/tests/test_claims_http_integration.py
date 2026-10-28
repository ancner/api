"""Real JWT and machine credentials, exact independent scopes and permanent recovery."""

from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from test_auth_http_integration import ORIGIN
from test_auth_http_integration import real_http as real_http
from test_data_foundation import keys
from test_data_type_http_integration import prepare
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case

from api_platform.bootstrap.app import create_app
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer
from api_platform.infrastructure.token_limiter import RedisTokenLimiter

SUPERSEDED = (
    "Superseded by ADR-042: claims now come from record status (no publish step, repeat "
    "claims per model); see test_status_claims_integration.py."
)


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skip(reason=SUPERSEDED),
]


@pytest.fixture
async def claim_api(real_http, settings, monkeypatch):
    original, case, headers = await prepare(real_http)
    resources = replace(
        real_http[3].state.resources, data=AeadDataProtector(keys(), JcsCanonicalizer())
    )

    @asynccontextmanager
    async def factory(_):
        yield resources

    monkeypatch.setenv("API_DATA_ENABLED", "true")
    monkeypatch.setenv("API_DATA_CLAIMS_ENABLED", "true")
    app = create_app(settings, resource_factory=factory)
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app, client=(case["address"], 12345)),
            base_url=ORIGIN,
            cookies=original.cookies,
            headers={"Origin": ORIGIN},
        ) as client:
            assert (
                await client.post(
                    "/api/v1/auth/reauthenticate",
                    headers=headers,
                    json={"password": case["password"]},
                )
            ).status_code == 200
            created = await client.post(
                "/api/v1/data-types",
                headers=headers,
                json={
                    "code": "accounts",
                    "name": "Accounts",
                    "definition": {"mode": "content", "scope": "owner"},
                },
            )
            type_id = created.json()["data"]["id"]
            assert (
                await client.put(
                    f"/api/v1/data-types/{type_id}/status",
                    headers=headers,
                    json={"status": "active", "expected_revision": 1},
                )
            ).status_code == 200
            source = await client.post(
                "/api/v1/data-records",
                headers=headers,
                json={
                    "type_id": type_id,
                    "submission_id": str(uuid4()),
                    "payload": {"secret": "synthetic-only"},
                },
            )
            record_id = source.json()["data"]["id"]
            assert (
                await client.put(
                    f"/api/v1/data-publications/{record_id}",
                    headers=headers,
                    json={"status": "published", "expected_revision": 0},
                )
            ).status_code == 201
            yield client, case, headers, type_id


async def test_jwt_claim_replay_history_no_candidate_and_conflict(claim_api):
    client, _, headers, type_id = claim_api
    body = dict(type_id=type_id, request_id=str(uuid4()))
    response = await client.post("/api/v1/data-claims", headers=headers, json=body)
    assert response.status_code == 201 and response.json()["data"]["outcome"] == "allocated"
    value = response.json()["data"]
    assert "secret" not in response.text and response.headers["cache-control"] == "no-store"
    replay = await client.post("/api/v1/data-claims", headers=headers, json=body)
    assert replay.status_code == 200 and replay.json()["data"] == value
    assert (
        await client.get(
            "/api/v1/data-claims", headers=headers, params={"request_id": body["request_id"]}
        )
    ).json()["data"]["items"] == [value]
    assert (await client.get(f"/api/v1/data-claims/{value['id']}/payload", headers=headers)).json()[
        "data"
    ] == {"secret": "synthetic-only"}
    empty = await client.post(
        "/api/v1/data-claims", headers=headers, json=dict(type_id=type_id, request_id=str(uuid4()))
    )
    assert empty.status_code == 201 and empty.json()["data"]["outcome"] == "no_candidate"
    assert (
        await client.post(
            "/api/v1/data-claims", headers=headers, json=body | {"type_id": str(uuid4())}
        )
    ).status_code == 409


async def test_machine_scopes_foreign_404_revocation_and_replacement_preserve_subject(claim_api):
    client, case, headers, type_id = claim_api
    created = await client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "username": "claim_machine",
            "display_name": "Claim machine",
            "role_code": "api_user",
        },
    )
    assert created.status_code == 201
    machine = created.json()["data"]["id"]
    ids = []

    async def issue(scopes):
        response = await client.post(
            f"/api/v1/users/{machine}/tokens",
            headers=headers,
            json={"name": "Claim fixture", "scopes": scopes},
        )
        assert response.status_code == 201
        token = response.json()["data"]
        ids.append(UUID(token["id"]))
        return token, {"Authorization": "Bearer " + token["token"]}

    try:
        claim_token, claim_headers = await issue(["data.claim"])
        body = dict(type_id=type_id, request_id=str(uuid4()))
        response = await client.post("/api/v1/data-claims", headers=claim_headers, json=body)
        assert response.status_code == 201
        value = response.json()["data"]
        path = f"/api/v1/data-claims/{value['id']}"
        assert (await client.get("/api/v1/data-claims", headers=claim_headers)).status_code == 403
        assert (await client.get(path, headers=claim_headers)).status_code == 403
        assert (await client.get(path + "/payload", headers=claim_headers)).status_code == 403
        assert (
            await client.get(path, headers=headers)
        ).status_code == 404  # Superadmin has no claim-self bypass.
        assert (await client.get(path + "/payload", headers=headers)).status_code == 404
        _, read_headers = await issue(["data.claim.read"])
        assert (await client.get("/api/v1/data-claims", headers=read_headers)).status_code == 200
        assert (
            await client.post("/api/v1/data-claims", headers=read_headers, json=body)
        ).status_code == 403
        assert (await client.get(path, headers=read_headers)).json()["data"] == value
        assert (await client.get(path + "/payload", headers=read_headers)).status_code == 403
        _, raw_headers = await issue(["data.claim.payload.read"])
        raw = await client.get(path + "/payload", headers=raw_headers)
        assert raw.status_code == 200 and raw.json()["data"] == {"secret": "synthetic-only"}
        assert raw.headers["cache-control"] == "no-store" and "set-cookie" not in raw.headers
        assert (
            await client.delete(
                f"/api/v1/users/{machine}/tokens/{claim_token['id']}", headers=headers
            )
        ).status_code == 200
        assert (
            await client.post("/api/v1/data-claims", headers=claim_headers, json=body)
        ).status_code == 401
        _, replacement = await issue(["data.claim"])
        replay = await client.post("/api/v1/data-claims", headers=replacement, json=body)
        assert replay.status_code == 200 and replay.json()["data"] == value
        assert (
            await client.post(
                "/api/v1/data-claims", headers=replacement, json=body | {"request_id": str(uuid4())}
            )
        ).json()["data"]["outcome"] == "no_candidate"
    finally:
        if ids:
            await case["redis"].delete(*(RedisTokenLimiter.key(identifier) for identifier in ids))
