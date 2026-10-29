"""``POST /api/v1/{route}/{method}``: the route's bound methods, the model in ``model``.

Credential optional: a Bearer token / key / session acts as that member; no credential acts as
the model's public principal where the route admits it. Registered after every fixed path, so
it can never shadow one; unknown routes and unbound methods are plain 404s.
"""

from typing import Protocol, cast

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_route_calls import CallResult
from api_platform.application.data_types import DataActor
from api_platform.domain.data_routes import CODE_PATTERN, RESERVED_ROUTE_CODES
from api_platform.domain.data_rules import Json
from api_platform.presentation.auth import ProtocolFailure, bearer
from api_platform.presentation.client import client_ip
from api_platform.presentation.data_types import request_body

router = APIRouter(prefix="/api/v1")


class OpenOperations(Protocol):
    async def open_actor(self, bearer: str | None) -> DataActor | None: ...
    async def route_call(
        self,
        actor: DataActor | None,
        route: str,
        method: str,
        body: dict[str, Json],
        address: str,
        request_id: str,
    ) -> CallResult: ...


def operations(request: Request) -> OpenOperations:
    value = getattr(request.app.state, "data_states", None)
    if value is None:
        raise DataUnavailableError()
    return cast(OpenOperations, value)


@router.api_route("/{route}/{method}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def dispatch(route: str, method: str, request: Request) -> JSONResponse:
    if (
        request.method != "POST"
        or not CODE_PATTERN.fullmatch(route)
        or route in RESERVED_ROUTE_CODES
        or not method.isalnum()
        or len(method) > 32
    ):
        raise ProtocolFailure(404, "RESOURCE_NOT_FOUND")
    service = operations(request)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    token = bearer(request) if request.headers.getlist("authorization") else None
    actor = await service.open_actor(token)
    payload = await request_body(request)
    result = await service.route_call(
        actor,
        route,
        method,
        payload,
        client_ip(request, "unknown"),
        request.state.request_id,
    )
    return JSONResponse(
        result.body, status_code=result.status, headers={"Cache-Control": "no-store"}
    )
