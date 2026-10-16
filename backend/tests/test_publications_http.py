"""Publication transport, error envelopes, input limits and default-off routing."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from test_data_publications import case, existing

from api_platform.application.data_publications import PublicationConflict
from api_platform.bootstrap.app import create_app
from api_platform.presentation.data_publications import router


@pytest.fixture
async def publication_http(settings):
    _, actor, _, _, _, meta = case()
    value = existing(meta, actor)
    service = SimpleNamespace(
        actor=AsyncMock(return_value=actor),
        preflight=AsyncMock(),
        get=AsyncMock(return_value=value),
        page=AsyncMock(return_value=([value], 1)),
        set_status=AsyncMock(return_value=(value, True)),
    )

    @asynccontextmanager
    async def resources(_):
        yield SimpleNamespace(identity=None, data=None)

    app = create_app(settings, resource_factory=resources)
    app.include_router(router)
    async with app.router.lifespan_context(app):
        app.state.data_publications = service
        async with AsyncClient(
            transport=ASGITransport(app), base_url="https://unit.test"
        ) as client:
            client.headers["Authorization"] = "Bearer synthetic-unit-only"
            yield client, service, value


async def test_metadata_shape_create_no_store_and_idempotent_response(publication_http):
    client, service, value = publication_http
    path = f"/api/v1/data-publications/{value.record_id}"
    body = dict(status="published", expected_revision=0)
    response = await client.put(path, json=body)
    assert response.status_code == 201
    assert set(response.json()["data"]) == {
        "record_id",
        "type_id",
        "status",
        "revision",
        "created_at",
        "updated_at",
    }
    assert response.headers["cache-control"] == "no-store"
    service.set_status.return_value = value, False
    assert (await client.put(path, json=body)).status_code == 200
    assert (await client.get(path)).status_code == 200
    listing = await client.get("/api/v1/data-publications?status=published")
    assert listing.json()["data"]["total"] == 1


@pytest.mark.parametrize(
    "query",
    ["status=other", "page=0", "page_size=101", "page=1&page=2", "owner_id=unknown", "type_id=bad"],
)
async def test_invalid_filters(publication_http, query):
    client, service, _ = publication_http
    assert (await client.get("/api/v1/data-publications?" + query)).status_code == 422
    service.page.assert_not_awaited()


@pytest.mark.parametrize(
    "body",
    [
        b'{"status":"published","expected_revision":true}',
        b'{"status":"published","expected_revision":0,"expected_revision":1}',
        b'{"status":"published","expected_revision":0,"secret":"no"}',
        b'{"status":"published","expected_revision":-1}',
        b"{}",
    ],
)
async def test_strict_body(publication_http, body):
    client, service, value = publication_http
    response = await client.put(
        f"/api/v1/data-publications/{value.record_id}",
        content=body,
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
    service.set_status.assert_not_awaited()


async def test_body_limit_cookie_only_and_named_conflict(publication_http):
    client, service, value = publication_http
    path = f"/api/v1/data-publications/{value.record_id}"
    assert (
        await client.put(path, content=b"x" * 16385, headers={"Content-Type": "application/json"})
    ).status_code == 413
    service.set_status.side_effect = PublicationConflict("DATA_PUBLICATION_DUPLICATE")
    response = await client.put(path, json=dict(status="published", expected_revision=0))
    assert response.status_code == 409
    assert response.json()["data"]["error_code"] == "DATA_PUBLICATION_DUPLICATE"
    del client.headers["Authorization"]
    assert (await client.get(path, headers={"Cookie": "synthetic-only"})).status_code == 401


async def test_disabled_routes(settings, monkeypatch):
    monkeypatch.setenv("API_DATA_CLAIMS_ENABLED", "false")
    app = create_app(settings)
    async with AsyncClient(transport=ASGITransport(app), base_url="https://unit.test") as client:
        assert (await client.get("/api/v1/data-publications")).status_code == 404
        assert (await client.get("/api/v1/data-claims")).status_code == 404


def test_publication_profile_does_not_advertise_unimplemented_claims():
    from api_platform.application.identity_http import profile_summary
    from api_platform.domain.claim_rules import CLAIM_ACTIONS

    result = profile_summary(
        uuid4(), "human", "super_admin", CLAIM_ACTIONS, machine=False, publications_enabled=True
    )
    assert result["actions"] == ["data.publish.manage"]
    assert result["ranges"] == {"data.publish.manage": ["all"]}
