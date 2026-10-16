"""Strict statistic transport, independent feature gates and safe error envelopes."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from test_data_types import identity

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_statistics import StatisticSnapshot
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import IdentityForbidden
from api_platform.bootstrap.app import create_app
from api_platform.presentation.data_statistics import claims_router, records_router

NOW = datetime.now(UTC)
PARAMS = {"created_from": (NOW - timedelta(days=7)).isoformat(), "created_to": NOW.isoformat()}


@pytest.fixture
async def statistic_http(settings):
    _, _, actor = identity()

    async def query(_actor, kind, filters):
        counts = dict(total=0)
        if kind == "publications":
            counts.update(published=0, withdrawn=0)
        elif kind == "claims":
            counts.update(allocated=0, no_candidate=0)
        return StatisticSnapshot(NOW, counts), "self" if kind != "publications" else "all"

    service = SimpleNamespace(
        actor=AsyncMock(return_value=actor), query=AsyncMock(side_effect=query)
    )

    @asynccontextmanager
    async def resources(_):
        yield SimpleNamespace(identity=None, data=None)

    app = create_app(settings, resource_factory=resources)
    app.include_router(records_router)
    app.include_router(claims_router)
    async with app.router.lifespan_context(app):
        app.state.data_statistics = service
        async with AsyncClient(
            transport=ASGITransport(app),
            base_url="https://unit.test",
            headers={"Authorization": "Bearer synthetic-unit-only"},
        ) as client:
            yield client, service


@pytest.mark.parametrize(
    "kind,keys",
    [
        ("records", {"total"}),
        ("publications", {"total", "published", "withdrawn"}),
        ("claims", {"total", "allocated", "no_candidate"}),
    ],
)
async def test_strict_shape_zero_and_no_store(statistic_http, kind, keys):
    client, service = statistic_http
    response = await client.get(f"/api/v1/data-statistics/{kind}", params=PARAMS)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    value = response.json()["data"]
    assert set(value) == {"scope", "created_from", "created_to", "as_of", "counts"}
    assert set(value["counts"]) == keys and set(value["counts"].values()) == {0}
    assert service.query.await_args.args[1] == kind


@pytest.mark.parametrize(
    "extra",
    [
        {"type_id": "bad"},
        {"created_from": "2026-01-01"},
        {"created_to": "2026-01-02T00:00:00"},
        {"created_from": ""},
        {"created_to": PARAMS["created_from"]},
        {"created_to": (NOW + timedelta(days=32)).isoformat()},
        {"page": "1"},
        {"payload": "synthetic"},
        {"subject_id": "bad"},
    ],
)
async def test_invalid_parameters_never_query(statistic_http, extra):
    client, service = statistic_http
    response = await client.get("/api/v1/data-statistics/records", params=PARAMS | extra)
    assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
    service.query.assert_not_awaited()


async def test_missing_duplicate_owner_and_bearer_rules(statistic_http):
    client, service = statistic_http
    path = "/api/v1/data-statistics/claims"
    assert (await client.get(path)).status_code == 422
    assert (
        await client.get(path, params=list(PARAMS.items()) + [("created_to", PARAMS["created_to"])])
    ).status_code == 422
    assert (
        await client.get(path, params=PARAMS | {"owner_id": "00000000-0000-4000-8000-000000000001"})
    ).status_code == 422
    service.query.assert_not_awaited()
    del client.headers["Authorization"]
    assert (await client.get(path, params=PARAMS)).status_code == 401


@pytest.mark.parametrize(
    "exception,status,code",
    [
        (DataUnavailableError(), 503, "DATA_UNAVAILABLE"),
        (AuthenticationFailed(), 401, "AUTH_INVALID"),
        (IdentityForbidden(), 403, "AUTH_FORBIDDEN"),
    ],
)
async def test_safe_errors(statistic_http, exception, status, code):
    client, service = statistic_http
    service.query.side_effect = exception
    response = await client.get("/api/v1/data-statistics/records", params=PARAMS)
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["data"]["error_code"] == code


async def test_independent_disabled_routes(settings, monkeypatch):
    app = create_app(settings)
    async with AsyncClient(transport=ASGITransport(app), base_url="https://unit.test") as client:
        for kind in ("records", "publications", "claims"):
            response = await client.get(f"/api/v1/data-statistics/{kind}", params=PARAMS)
            assert response.status_code == 404 and response.headers["cache-control"] == "no-store"
    monkeypatch.setenv("API_DATA_ENABLED", "true")
    async with AsyncClient(
        transport=ASGITransport(create_app(settings)), base_url="https://unit.test"
    ) as client:
        assert (
            await client.get("/api/v1/data-statistics/records", params=PARAMS)
        ).status_code == 503
        assert (
            await client.get("/api/v1/data-statistics/claims", params=PARAMS)
        ).status_code == 404
        assert (
            await client.get("/api/v1/data-statistics/publications", params=PARAMS)
        ).status_code == 404
