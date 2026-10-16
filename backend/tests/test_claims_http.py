"""Strict claim protocol, status semantics, secret-free metadata and no-store failures."""

from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from test_data_claims import case, result

from api_platform.application.data_claims import ClaimRequestConflict
from api_platform.bootstrap.app import create_app
from api_platform.presentation.data_claims import router


@pytest.fixture
async def claim_http(settings):
    _, actor, _, _, _, meta, _ = case()
    value = result(actor, meta)
    service = SimpleNamespace(
        actor=AsyncMock(return_value=actor),
        preflight=AsyncMock(),
        allocate=AsyncMock(return_value=(value, True)),
        get=AsyncMock(return_value=value),
        page=AsyncMock(return_value=([value], 1)),
        payload=AsyncMock(return_value={"secret": "synthetic-only"}),
    )

    @asynccontextmanager
    async def resources(_):
        yield SimpleNamespace(identity=None, data=None)

    app = create_app(settings, resource_factory=resources)
    app.include_router(router)
    async with app.router.lifespan_context(app):
        app.state.data_claims = service
        async with AsyncClient(
            transport=ASGITransport(app), base_url="https://unit.test"
        ) as client:
            client.headers["Authorization"] = "Bearer synthetic-unit-only"
            yield client, service, value


async def test_allocated_and_empty_created_replay_and_separate_raw_read(claim_http):
    client, service, value = claim_http
    body = dict(type_id=str(value.type_id), request_id=str(value.request_id))
    first = await client.post("/api/v1/data-claims", json=body)
    assert first.status_code == 201
    assert set(first.json()["data"]) == {
        "id",
        "request_id",
        "type_id",
        "outcome",
        "record_id",
        "created_at",
    }
    assert "synthetic-only" not in first.text
    assert first.headers["cache-control"] == "no-store"
    service.allocate.return_value = value, False
    assert (await client.post("/api/v1/data-claims", json=body)).status_code == 200
    service.allocate.return_value = replace(value, outcome="no_candidate", record_id=None), True
    empty = await client.post("/api/v1/data-claims", json=body)
    assert empty.status_code == 201 and empty.json()["data"]["record_id"] is None
    path = f"/api/v1/data-claims/{value.id}"
    assert (await client.get(path)).status_code == 200
    raw = await client.get(path + "/payload")
    assert raw.json()["data"] == {"secret": "synthetic-only"}
    assert raw.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "query",
    ["page=0", "page_size=101", "page=1&page=2", "subject_id=bad", "request_id=bad", "type_id=bad"],
)
async def test_bad_filters(claim_http, query):
    client, service, _ = claim_http
    assert (await client.get("/api/v1/data-claims?" + query)).status_code == 422
    service.page.assert_not_awaited()


@pytest.mark.parametrize("kind", ["extra", "duplicate", "bad_uuid", "version", "large", "query"])
async def test_bad_write_inputs_do_not_reach_allocation(claim_http, kind):
    client, service, value = claim_http
    document = dict(type_id=str(value.type_id), request_id=str(value.request_id))
    path = "/api/v1/data-claims"
    if kind == "extra":
        document["subject_id"] = str(uuid4())
    elif kind == "bad_uuid":
        document["request_id"] = "x" * 36
    elif kind == "version":
        document["request_id"] = "00000000-0000-1000-8000-000000000000"
    elif kind == "query":
        path += "?force=true"
    if kind in {"duplicate", "large"}:
        content = (
            b'{"request_id":"one","request_id":"two"}' if kind == "duplicate" else b"x" * 16385
        )
        response = await client.post(
            path, content=content, headers={"Content-Type": "application/json"}
        )
    else:
        response = await client.post(path, json=document)
    assert response.status_code == (413 if kind == "large" else 422)
    assert response.headers["cache-control"] == "no-store"
    service.allocate.assert_not_awaited()


async def test_parameter_conflict_and_cookie_only_rejected(claim_http):
    client, service, value = claim_http
    service.allocate.side_effect = ClaimRequestConflict()
    response = await client.post(
        "/api/v1/data-claims",
        json=dict(type_id=str(value.type_id), request_id=str(value.request_id)),
    )
    assert response.status_code == 409
    assert response.json()["data"]["error_code"] == "DATA_CLAIM_REQUEST_CONFLICT"
    del client.headers["Authorization"]
    assert (
        await client.get("/api/v1/data-claims", headers={"Cookie": "synthetic-only"})
    ).status_code == 401
