"""Route configuration endpoints (managers) and the catalogue the editor needs (ADR-047)."""

from typing import Literal, Protocol, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field
from starlette.responses import JSONResponse

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_routes import DataRoute
from api_platform.application.data_types import DataActor
from api_platform.domain.data_routes import (
    ACCESS_GROUPS,
    CATALOG,
    NEED_TEXT,
    PRESETS,
    RESERVED_FIELDS,
    RouteSpec,
    default_states,
)
from api_platform.presentation.auth import EmptyBody, ProtocolFailure, bearer, body, success
from api_platform.presentation.identity import identifier, json_source

router = APIRouter(prefix="/api/v1/data-routes")

Mode = Literal["members", "key", "public"]


class RouteOperations(Protocol):
    async def actor(self, bearer: str) -> DataActor: ...
    async def route_list(self, actor: DataActor) -> list[DataRoute]: ...
    async def route_get(self, actor: DataActor, identifier: UUID) -> DataRoute: ...
    async def route_create(
        self, actor: DataActor, spec: RouteSpec, request_id: str
    ) -> DataRoute: ...
    async def route_update(
        self, actor: DataActor, identifier: UUID, expected: int, spec: RouteSpec, request_id: str
    ) -> DataRoute: ...
    async def route_delete(self, actor: DataActor, identifier: UUID, request_id: str) -> None: ...


class AccessBody(EmptyBody):
    submit: Mode
    claim: Mode
    read: Mode
    edit: Mode = "members"


class StateName(EmptyBody):
    code: str = Field(min_length=1, max_length=24)
    label: str = Field(min_length=1, max_length=20)


class RouteBody(EmptyBody):
    code: str = Field(min_length=3, max_length=32)
    name: str = Field(min_length=1, max_length=100)
    preset: str = Field(min_length=1, max_length=16)
    status: bool
    claimable: bool
    editable: bool = False
    methods: list[str] = Field(max_length=32)
    access: AccessBody
    public_rate_limit: int | None = Field(default=None, ge=1, le=100000)
    # Names for the four fixed states, keyed by unused / used / disabled / succeeded.
    states: dict[str, StateName] | None = None
    lease_seconds: int | None = Field(default=None, ge=10, le=604800)


class UpdateBody(RouteBody):
    expected_revision: int = Field(ge=1, le=2147483646)


def operations(request: Request) -> RouteOperations:
    value = getattr(request.app.state, "data_states", None)
    if value is None:
        raise DataUnavailableError()
    return cast(RouteOperations, value)


def spec_of(value: RouteBody) -> RouteSpec:
    return RouteSpec(
        value.code,
        value.name.strip(),
        value.preset,
        value.status,
        value.claimable,
        value.editable,
        tuple(value.methods),
        {group: getattr(value.access, group) for group in ACCESS_GROUPS},
        value.public_rate_limit,
        {base: {"code": s.code, "label": s.label} for base, s in value.states.items()}
        if value.states is not None
        else default_states(),
        value.lease_seconds,
    )


def summary(value: DataRoute) -> dict[str, object]:
    spec = value.spec
    return {
        "id": str(value.id),
        "code": spec.code,
        "name": spec.name,
        "preset": spec.preset,
        "status": spec.status,
        "claimable": spec.claimable,
        "editable": spec.editable,
        "methods": list(spec.methods),
        "access": spec.access,
        "public_rate_limit": spec.public_rate_limit,
        "states": spec.states,
        "lease_seconds": spec.lease_seconds,
        "revision": value.revision,
        "models": value.models,
        "created_at": value.created_at.isoformat(),
        "updated_at": value.updated_at.isoformat(),
    }


async def manager(request: Request) -> tuple[RouteOperations, DataActor]:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    return service, actor


@router.get("")
async def list_routes(request: Request) -> JSONResponse:
    service, actor = await manager(request)
    items = await service.route_list(actor)
    return success({"items": [summary(item) for item in items], "total": len(items)})


@router.get("/catalog")
async def catalog(request: Request) -> JSONResponse:
    """Presets, every method with its binding conditions, and the reserved field names."""
    await manager(request)
    return success(
        {
            "presets": [
                {
                    "code": preset.code,
                    "label": preset.label,
                    "summary": preset.summary,
                    "status": preset.status,
                    "claimable": preset.claimable,
                    "editable": preset.editable,
                    "methods": list(preset.methods),
                    "available": preset.available,
                    "states": preset.states or default_states(),
                    "lease_seconds": preset.lease_seconds,
                }
                for preset in PRESETS.values()
            ],
            "methods": [
                {
                    "name": spec.name,
                    "label": spec.label,
                    "group": spec.group,
                    "summary": spec.summary,
                    "needs": sorted(spec.needs),
                    "implemented": spec.implemented,
                }
                for name, spec in CATALOG.items()
            ],
            "need_text": NEED_TEXT,
            "reserved_fields": sorted(RESERVED_FIELDS),
            "access_groups": list(ACCESS_GROUPS),
        }
    )


@router.get("/{route_id}")
async def get_route(route_id: str, request: Request) -> JSONResponse:
    service, actor = await manager(request)
    return success(summary(await service.route_get(actor, identifier(route_id))))


@router.post("")
async def create_route(request: Request) -> JSONResponse:
    service, actor = await manager(request)
    json_source(request)
    parsed = cast(RouteBody, await body(request, RouteBody))
    saved = await service.route_create(actor, spec_of(parsed), request.state.request_id)
    return JSONResponse(
        {"code": 201, "message": "success", "data": summary(saved)}, status_code=201
    )


@router.put("/{route_id}")
async def update_route(route_id: str, request: Request) -> JSONResponse:
    service, actor = await manager(request)
    json_source(request)
    parsed = cast(UpdateBody, await body(request, UpdateBody))
    saved = await service.route_update(
        actor,
        identifier(route_id),
        parsed.expected_revision,
        spec_of(parsed),
        request.state.request_id,
    )
    return success(summary(saved))


@router.delete("/{route_id}")
async def delete_route(route_id: str, request: Request) -> JSONResponse:
    service, actor = await manager(request)
    await service.route_delete(actor, identifier(route_id), request.state.request_id)
    return success({})
