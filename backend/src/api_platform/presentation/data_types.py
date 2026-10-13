"""Bearer-only safe type catalogue and bounded configuration transport."""

from typing import Literal, Protocol, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field, JsonValue, ValidationError
from starlette.responses import JSONResponse

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_types import DataActor, DataType
from api_platform.domain.data_definition import decode_definition, encode_definition
from api_platform.domain.data_rules import DataPolicy, Json
from api_platform.presentation.auth import EmptyBody, ProtocolFailure, bearer, success
from api_platform.presentation.identity import identifier, json_source, pagination

router = APIRouter(prefix="/api/v1/data-types")


class TypeOperations(Protocol):
    async def actor(self, bearer: str) -> DataActor: ...
    async def preflight(self, actor: DataActor) -> None: ...
    async def page(self, actor: DataActor, page: int, size: int) -> tuple[list[DataType], int]: ...
    async def get(self, actor: DataActor, identifier: UUID) -> DataType: ...
    async def create(
        self, actor: DataActor, code: str, name: str, policy: DataPolicy, request_id: str
    ) -> DataType: ...
    async def edit(
        self, actor: DataActor, identifier: UUID, expected: int, policy: DataPolicy, request_id: str
    ) -> DataType: ...
    async def status(
        self,
        actor: DataActor,
        identifier: UUID,
        expected: int,
        target: Literal["active", "paused"],
        request_id: str,
    ) -> DataType: ...


class CreateType(EmptyBody):
    code: str = Field(min_length=3, max_length=64)
    name: str = Field(min_length=1, max_length=100)
    definition: dict[str, JsonValue]


class EditType(EmptyBody):
    expected_revision: int = Field(ge=1, le=2147483646)
    definition: dict[str, JsonValue]


class StatusType(EmptyBody):
    expected_revision: int = Field(ge=1, le=2147483646)
    status: Literal["active", "paused"]


def operations(request: Request) -> TypeOperations:
    service = getattr(request.app.state, "data_types", None)
    if service is None:
        raise DataUnavailableError()
    return cast(TypeOperations, service)


def summary(value: DataType) -> dict[str, object]:
    return {
        "id": str(value.id),
        "code": value.code,
        "name": value.name,
        "status": value.status,
        "revision": value.revision,
        "definition": encode_definition(value.policy),
        "created_at": value.created_at.isoformat(),
        "updated_at": value.updated_at.isoformat(),
        "frozen_at": value.frozen_at.isoformat() if value.frozen_at else None,
    }


@router.get("")
async def catalogue(request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    page, size = pagination(request)
    values, total = await service.page(actor, page, size)
    return success(
        {
            "items": [summary(value) for value in values],
            "total": total,
            "page": page,
            "page_size": size,
        }
    )


@router.get("/{type_id}")
async def detail(type_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    return success(summary(await service.get(actor, identifier(type_id))))


async def request_body(request: Request) -> dict[str, Json]:
    # Raw parsing delegated to the application port (strict decoder composed at startup).
    parser = getattr(request.app.state, "data_decoder", None)
    if parser is None:
        raise DataUnavailableError()
    json_source(request)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            raise ProtocolFailure(413, "PAYLOAD_TOO_LARGE")
        body.extend(chunk)
    return cast(dict[str, Json], parser(bytes(body)))


@router.post("")
async def create(request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    try:
        parsed = CreateType.model_validate(await request_body(request))
    except ValidationError:
        raise ProtocolFailure(422, "VALIDATION_FAILED") from None
    result = await service.create(
        actor,
        parsed.code,
        parsed.name,
        decode_definition(parsed.definition),
        request.state.request_id,
    )
    return JSONResponse(
        {"code": 201, "message": "success", "data": summary(result)}, status_code=201
    )


@router.put("/{type_id}/definition")
async def edit(type_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    try:
        parsed = EditType.model_validate(await request_body(request))
    except ValidationError:
        raise ProtocolFailure(422, "VALIDATION_FAILED") from None
    result = await service.edit(
        actor,
        identifier(type_id),
        parsed.expected_revision,
        decode_definition(parsed.definition),
        request.state.request_id,
    )
    return success(summary(result))


@router.put("/{type_id}/status")
async def change_status(type_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    try:
        parsed = StatusType.model_validate(await request_body(request))
    except ValidationError:
        raise ProtocolFailure(422, "VALIDATION_FAILED") from None
    result = await service.status(
        actor,
        identifier(type_id),
        parsed.expected_revision,
        parsed.status,
        request.state.request_id,
    )
    return success(summary(result))
