"""Secret-free ingestion response, strict identifiers and envelopes, bounded bodies."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid1, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from api_platform.application.data_records import DataConflict, RecordMetadata
from api_platform.application.data_types import DataActor
from api_platform.bootstrap.app import create_app


@pytest.fixture
async def record_http(settings, monkeypatch):
    monkeypatch.setenv("API_DATA_ENABLED", "true")
    meta = RecordMetadata(uuid4(), uuid4(), uuid4(), uuid4(), datetime.now(UTC), {})
    service = SimpleNamespace(
        actor=AsyncMock(return_value=DataActor(meta.owner_id, uuid4())),
        preflight=AsyncMock(),
        submit=AsyncMock(return_value=meta),
        page=AsyncMock(return_value=([meta], 1)),
        get=AsyncMock(return_value=meta),
        payload=AsyncMock(return_value={"password": "synthetic-sensitive-value"}),
    )

    @asynccontextmanager
    async def resources(_):
        yield SimpleNamespace(identity=None, data=None)

    app = create_app(settings, resource_factory=resources)
    async with app.router.lifespan_context(app):
        app.state.data_records = service
        async with AsyncClient(
            transport=ASGITransport(app), base_url="https://unit.test"
        ) as client:
            client.headers["Authorization"] = "Bearer synthetic-unit-only"
            yield client, service, meta


def envelope(meta):
    return {
        "type_id": str(meta.type_id),
        "submission_id": str(meta.submission_id),
        "payload": {"password": "synthetic-sensitive-value"},
    }


async def test_ingestion_returns_metadata_only_with_no_store_and_no_cookie(record_http):
    client, service, meta = record_http
    response = await client.post("/api/v1/data-records", json=envelope(meta))
    assert response.status_code == 201
    assert set(response.json()["data"]) == {
        "id",
        "seq",
        "type_id",
        "owner_id",
        "submission_id",
        "created_at",
        "projection",
        "status",
    }
    assert "synthetic-sensitive" not in response.text
    assert response.headers["cache-control"] == "no-store" and "set-cookie" not in response.headers
    service.submit.assert_awaited_once()


async def test_query_metadata_and_explicit_original_are_separate(record_http):
    client, service, meta = record_http
    for path in ("", "/" + str(meta.id)):
        response = await client.get("/api/v1/data-records" + path)
        assert response.status_code == 200 and "synthetic-sensitive" not in response.text
        assert response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers
    service.payload.assert_not_awaited()
    response = await client.get(f"/api/v1/data-records/{meta.id}/payload")
    assert response.status_code == 200
    assert response.json()["data"] == {"password": "synthetic-sensitive-value"}
    assert response.headers["cache-control"] == "no-store" and "set-cookie" not in response.headers


@pytest.mark.parametrize(
    "query",
    [
        "page=0",
        "page_size=101",
        "page=1&page=2",
        "secret=forbidden",
        "owner_id=invalid",
        "submission_id=" + str(uuid1()),
        "created_from=2026-01-01",
        "created_from=2026-01-02T00:00:00Z&created_to=2026-01-01T00:00:00Z",
        "order=sideways",
        "q=",
        "route_id=invalid",
        "where=not-json",
        "where=%5B1%5D",
        "where=%7B%7D",
        'where={"a":1,"b":1,"c":1,"d":1,"e":1}',
    ],
)
async def test_query_rejects_unknown_duplicate_and_invalid_filters(record_http, query):
    client, service, _ = record_http
    response = await client.get("/api/v1/data-records?" + query)
    assert response.status_code == 422
    assert response.json()["data"] == {"error_code": "VALIDATION_FAILED"}
    service.page.assert_not_awaited()


async def test_timestamp_filter_normalizes_offset_and_recovers_submission(record_http):
    client, service, meta = record_http
    response = await client.get(
        "/api/v1/data-records",
        params={
            "submission_id": str(meta.submission_id),
            "created_from": "2026-10-14T08:00:00+08:00",
        },
    )
    assert response.status_code == 200
    filters = service.page.await_args.args[1]
    assert filters.submission_id == meta.submission_id
    assert filters.created_from == datetime(2026, 10, 14, tzinfo=UTC)


@pytest.mark.parametrize(
    "change",
    [
        {"submission_id": str(uuid1())},
        {"owner_id": str(uuid4())},
        {"payload": []},
        {"fingerprint": "forbidden"},
        {"encryption_key_id": "forbidden"},
    ],
)
async def test_invalid_envelope_is_not_submitted(record_http, change):
    client, service, meta = record_http
    response = await client.post("/api/v1/data-records", json={**envelope(meta), **change})
    assert response.status_code == 422
    assert response.json()["data"] == {"error_code": "VALIDATION_FAILED"}
    service.submit.assert_not_awaited()


@pytest.mark.parametrize(
    "code", ["DATA_DUPLICATE", "DATA_SUBMISSION_CONFLICT", "DATA_TYPE_NOT_ACTIVE"]
)
async def test_conflict_contract_never_discloses_existing_identifiers(record_http, code):
    client, service, meta = record_http
    service.submit.side_effect = DataConflict(code)
    response = await client.post("/api/v1/data-records", json=envelope(meta))
    assert response.status_code == 409
    assert response.json()["data"] == {"error_code": code}
    assert str(meta.id) not in response.text and "synthetic-sensitive" not in response.text
    assert "set-cookie" not in response.headers


async def test_cookie_alone_query_and_size_boundaries(record_http):
    client, service, meta = record_http
    assert (
        await client.post("/api/v1/data-records?payload=forbidden", json=envelope(meta))
    ).status_code == 422
    assert (
        await client.post(
            "/api/v1/data-records",
            content=b"x" * 65537,
            headers={"Content-Type": "application/json"},
        )
    ).status_code == 413
    service.submit.assert_not_awaited()
    client.headers.pop("Authorization")
    response = await client.post(
        "/api/v1/data-records", headers={"Cookie": "synthetic-only"}, json=envelope(meta)
    )
    assert response.status_code == 401 and "set-cookie" not in response.headers


async def test_list_accepts_keyword_route_field_filters_and_order(record_http):
    client, service, _ = record_http
    route = str(uuid4())
    response = await client.get(
        "/api/v1/data-records",
        params={
            "q": "alice",
            "route_id": route,
            "order": "desc",
            "where": '{"phone": "138", "vip": true}',
        },
    )
    assert response.status_code == 200
    filters = service.page.await_args.args[1]
    assert filters.search == "alice" and str(filters.route_id) == route
    assert filters.descending is True
    assert filters.where == (("phone", "138"), ("vip", True))
