"""No database calls in routes; strict bounded inputs and secret-free response shape."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from api_platform.application.data_types import (
    DataActor,
    DataPolicyChanged,
    DataType,
    DataTypeNotEmpty,
)
from api_platform.bootstrap.app import create_app
from api_platform.domain.data_rules import DataPolicy


@pytest.fixture
async def type_http(settings, monkeypatch):
    monkeypatch.setenv("API_DATA_ENABLED", "true")
    now = datetime.now(UTC)
    value = DataType(
        uuid4(),
        "accounts",
        "Accounts",
        "draft",
        1,
        DataPolicy("content", "owner"),
        uuid4(),
        now,
        now,
    )
    service = SimpleNamespace(
        actor=AsyncMock(return_value=DataActor(value.creator_id, uuid4())),
        preflight=AsyncMock(),
        create=AsyncMock(return_value=value),
        get=AsyncMock(return_value=value),
        page=AsyncMock(return_value=([value], 1)),
        edit=AsyncMock(return_value=value),
        status=AsyncMock(return_value=value),
        rename=AsyncMock(return_value=value),
        delete=AsyncMock(return_value=3),
    )

    @asynccontextmanager
    async def resources(_):
        yield SimpleNamespace(identity=None, data=None)

    app = create_app(settings, resource_factory=resources)
    async with app.router.lifespan_context(app):
        app.state.data_types = service
        async with AsyncClient(
            transport=ASGITransport(app), base_url="https://unit.test"
        ) as client:
            client.headers["Authorization"] = "Bearer synthetic-unit-only"
            yield client, service, value


async def test_safe_catalogue_create_and_definition_contract(type_http):
    client, service, value = type_http
    response = await client.post(
        "/api/v1/data-types",
        json={
            "code": "accounts",
            "name": "Accounts",
            "definition": {"mode": "content", "scope": "owner"},
        },
    )
    assert response.status_code == 201
    data = response.json()["data"]
    assert set(data) == {
        "id",
        "code",
        "name",
        "status",
        "revision",
        "definition",
        "created_at",
        "updated_at",
        "frozen_at",
        "route_id",
        "seq_start",
        "next_seq",
    }
    assert response.headers["cache-control"] == "no-store" and "set-cookie" not in response.headers
    service.create.assert_awaited_once()
    listed = await client.get("/api/v1/data-types")
    assert listed.json()["data"]["total"] == 1
    assert listed.json()["data"]["page_size"] == 20
    detail = await client.get(f"/api/v1/data-types/{value.id}")
    assert detail.json()["data"] == data
    assert (
        await client.put(
            f"/api/v1/data-types/{value.id}/definition",
            json={"expected_revision": 1, "definition": {"mode": "content", "scope": "type"}},
        )
    ).status_code == 200
    assert (
        await client.put(
            f"/api/v1/data-types/{value.id}/status",
            json={"expected_revision": 1, "status": "active"},
        )
    ).status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        b'{"code":"accounts","code":"other","name":"N","definition":{}}',
        b'{"code":"accounts","name":"N","definition":{"mode":"content","scope":"owner","script":"forbidden"}}',
        b'{"code":"accounts","name":"N","definition":{"mode":"content","scope":"owner"},"owner_id":"forbidden"}',
        b'{"code":"accounts","name":"N","definition":{"mode":"content","scope":"owner"},"secret":1e99999999999999999999999999999}',
    ],
)
async def test_invalid_body_rejected_without_echo_or_use_case(type_http, body):
    client, service, _ = type_http
    response = await client.post(
        "/api/v1/data-types", content=body, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json()["data"] == {"error_code": "VALIDATION_FAILED"}
    service.create.assert_not_awaited()


async def test_limit_credential_and_query_boundaries(type_http):
    client, service, _ = type_http
    response = await client.post(
        "/api/v1/data-types", content=b"x" * 65537, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 413
    service.create.assert_not_awaited()
    assert (await client.get("/api/v1/data-types?page=0")).status_code == 422
    assert (await client.get("/api/v1/data-types?page_size=101")).status_code == 422
    assert (await client.get("/api/v1/data-types?page=1&page=2")).status_code == 422
    client.headers.pop("Authorization")
    response = await client.get("/api/v1/data-types", headers={"Cookie": "synthetic-only"})
    assert response.status_code == 401
    assert "set-cookie" not in response.headers


async def test_default_disabled_feature_does_not_register_type_routes(settings):
    @asynccontextmanager
    async def resources(_):
        yield SimpleNamespace(identity=None, data=None)

    app = create_app(settings, resource_factory=resources)
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app), base_url="https://unit.test"
        ) as client:
            assert (await client.get("/api/v1/data-types")).status_code == 404


async def test_rename_delete_and_batch_contracts(type_http):
    client, service, value = type_http
    path = f"/api/v1/data-types/{value.id}"
    renamed = await client.put(f"{path}/name", json={"expected_revision": 1, "name": " New "})
    assert renamed.status_code == 200
    assert service.rename.await_args.args[3] == "New"
    assert (
        await client.put(f"{path}/name", json={"expected_revision": 1, "name": ""})
    ).status_code == 422

    deleted = await client.request("DELETE", path, json={"delete_data": True})
    assert deleted.json()["data"] == {"id": str(value.id), "deleted_records": 3}
    service.delete.assert_awaited_with(
        service.actor.return_value, value.id, True, deleted.headers["x-request-id"]
    )

    service.delete.side_effect = DataTypeNotEmpty(3)
    refused = await client.request("DELETE", path, json={})
    assert (
        refused.status_code == 409 and refused.json()["data"]["error_code"] == "DATA_TYPE_NOT_EMPTY"
    )

    other = uuid4()
    service.status.side_effect = [value, DataPolicyChanged()]
    batch = await client.post(
        "/api/v1/data-types/batch",
        json={"action": "pause", "ids": [str(value.id), str(other)]},
    )
    items = batch.json()["data"]["items"]
    assert [i["ok"] for i in items] == [True, False]
    assert items[1]["error"] == "DATA_POLICY_CHANGED"
    for bad in (
        {"action": "pause", "ids": []},
        {"action": "pause", "ids": [str(value.id), str(value.id)]},
        {"action": "wipe", "ids": [str(value.id)]},
    ):
        assert (await client.post("/api/v1/data-types/batch", json=bad)).status_code == 422
