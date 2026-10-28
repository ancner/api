"""Real credential composition and encrypted source publication through HTTP."""

from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from test_auth_http_integration import real_http as real_http
from test_data_foundation import keys
from test_data_type_http_integration import prepare
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case

from api_platform.bootstrap.app import create_app
from api_platform.bootstrap.data_publication_operations import ComposedPublicationOperations
from api_platform.bootstrap.data_record_operations import ComposedRecordOperations
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer
from api_platform.presentation.data_publications import router as publication_router
from api_platform.presentation.data_records import router as record_router

SUPERSEDED = (
    "Superseded by ADR-042: claims now come from record status (no publish step, repeat "
    "claims per model); see test_status_claims_integration.py."
)


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skip(reason=SUPERSEDED),
]


async def test_real_jwt_publication_reauthentication_and_recovery(real_http):
    client, case, headers = await prepare(real_http)
    app = real_http[3]
    resources = replace(app.state.resources, data=AeadDataProtector(keys(), JcsCanonicalizer()))
    app.state.data_records = ComposedRecordOperations(resources, app.state.data_types)
    app.state.data_publications = ComposedPublicationOperations(resources, app.state.data_types)
    app.include_router(record_router)
    app.include_router(publication_router)
    assert (await client.get("/api/v1/data-publications", headers=headers)).status_code == 403
    assert (
        await client.post(
            "/api/v1/auth/reauthenticate", headers=headers, json={"password": case["password"]}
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
            "payload": {"secret": "synthetic-sensitive-only"},
        },
    )
    record_id = source.json()["data"]["id"]
    path = "/api/v1/data-publications/" + record_id
    body = {"status": "published", "expected_revision": 0}
    first = await client.put(path, headers=headers, json=body)
    assert first.status_code == 201 and "secret" not in first.text
    recovered = await client.get(path, headers=headers)
    assert recovered.json()["data"] == first.json()["data"]
    assert recovered.headers["cache-control"] == "no-store"
    assert (await client.put(path, headers=headers, json=body)).status_code == 409
    assert (
        await client.put(
            path, headers=headers, json={"status": "withdrawn", "expected_revision": 1}
        )
    ).json()["data"]["revision"] == 2
    assert (await client.get(path + "/payload", headers=headers)).status_code == 404


async def test_enabled_startup_composes_publication_and_claims(real_http, settings, monkeypatch):
    _, _, headers = await prepare(real_http)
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
        assert app.state.data_publications is not None
        async with AsyncClient(
            transport=ASGITransport(app), base_url="https://unit.test"
        ) as client:
            profile = (await client.get("/api/v1/me", headers=headers)).json()["data"]
            assert profile["ranges"]["data.publish.manage"] == ["all"]
            for action in ("data.claim", "data.claim.read", "data.claim.payload.read"):
                assert profile["ranges"][action] == ["self"]
            assert (
                await client.get("/api/v1/data-publications", headers=headers)
            ).status_code == 403
            history = await client.get("/api/v1/data-claims", headers=headers)
            assert history.status_code == 200 and history.json()["data"]["total"] == 0
