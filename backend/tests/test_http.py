import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from httpx import ASGITransport, AsyncClient
from starlette.types import Receive, Scope, Send

from api_platform.bootstrap.app import create_app
from api_platform.bootstrap.logging import JsonFormatter
from api_platform.bootstrap.resources import Resources
from api_platform.bootstrap.settings import Settings
from api_platform.presentation.http import RequestContextMiddleware


async def test_no_business_or_documentation_routes_and_resources_are_released(
    settings: Settings,
) -> None:
    calls: list[str] = []

    @asynccontextmanager
    async def resources(_: Settings) -> AsyncIterator[Resources]:
        calls.append("opened")
        try:
            yield cast(Resources, object())
        finally:
            calls.append("closed")

    app = create_app(settings, resource_factory=resources)
    assert app.openapi_url is None and app.docs_url is None and app.redoc_url is None
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
            for path in ("context", "login", "refresh", "logout"):
                assert (await client.post("/api/v1/auth/" + path, json={})).status_code == 503
            response = await client.get(
                "/not-found?token=secret", headers={"X-Request-ID": "untrusted"}
            )
            assert response.status_code == 404
            assert response.json() == {"code": 404, "message": "Request rejected", "data": None}
            assert len(response.headers["x-request-id"]) == 32
    assert calls == ["opened", "closed"]
    assert not hasattr(app.state, "resources")


async def test_unhandled_error_is_sanitized_and_correlated() -> None:
    async def broken(scope: Scope, receive: Receive, send: Send) -> None:
        raise RuntimeError("password-secret")

    async with AsyncClient(
        transport=ASGITransport(RequestContextMiddleware(broken)), base_url="http://test"
    ) as client:
        response = await client.get("/")
    assert response.status_code == 500
    assert response.json()["message"] == "Internal server error"
    assert "secret" not in response.text
    assert len(response.headers["x-request-id"]) == 32


def test_log_formatter_does_not_serialize_sensitive_message_or_exception() -> None:
    secret = "synthetic-password-token-key"
    record = logging.LogRecord("test", logging.ERROR, __file__, 1, secret, (), None)
    record.event = secret
    record.request_id = "untrusted\r\nheader"
    try:
        raise ValueError(secret)
    except ValueError as error:
        record.exc_info = (ValueError, error, error.__traceback__)
    output = JsonFormatter().format(record)
    assert secret not in output
    assert "untrusted" not in output
    assert json.loads(output)["exception_type"] == "ValueError"
