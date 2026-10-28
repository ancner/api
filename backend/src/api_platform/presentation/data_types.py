"""Bearer-only safe type catalogue and bounded configuration transport."""

from typing import Literal, Protocol, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field, JsonValue, ValidationError
from starlette.responses import JSONResponse

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_types import (
    DataActor,
    DataPolicyChanged,
    DataType,
    DataTypeNotEmpty,
)
from api_platform.application.identity_tokens import IdentityNotFound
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
        self,
        actor: DataActor,
        code: str,
        name: str,
        policy: DataPolicy,
        request_id: str,
        seq_start: int = 1,
        route: str = "open",
    ) -> DataType: ...
    async def edit(
        self, actor: DataActor, identifier: UUID, expected: int, policy: DataPolicy, request_id: str
    ) -> DataType: ...
    async def rename(
        self, actor: DataActor, identifier: UUID, expected: int, name: str, request_id: str
    ) -> DataType: ...
    async def delete(
        self, actor: DataActor, identifier: UUID, delete_data: bool, request_id: str
    ) -> int: ...
    async def status(
        self,
        actor: DataActor,
        identifier: UUID,
        expected: int,
        target: Literal["active", "paused"],
        request_id: str,
    ) -> DataType: ...


class RenameType(EmptyBody):
    expected_revision: int = Field(ge=1, le=2147483646)
    name: str = Field(min_length=1, max_length=100)


class DeleteType(EmptyBody):
    delete_data: bool = False


class BatchTypes(EmptyBody):
    action: Literal["activate", "pause", "delete"]
    ids: list[str] = Field(min_length=1, max_length=50)
    delete_data: bool = False


class CreateType(EmptyBody):
    code: str = Field(min_length=3, max_length=64)
    name: str = Field(min_length=1, max_length=100)
    seq_start: int = Field(default=1, ge=1, le=2**53)
    route: str = Field(default="open", min_length=3, max_length=32)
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
        "route_id": str(value.route_id) if value.route_id else None,
        "seq_start": value.seq_start,
        "next_seq": value.next_seq,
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
        parsed.seq_start,
        parsed.route,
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


@router.put("/{type_id}/name")
async def rename(type_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    try:
        parsed = RenameType.model_validate(await request_body(request))
    except ValidationError:
        raise ProtocolFailure(422, "VALIDATION_FAILED") from None
    result = await service.rename(
        actor,
        identifier(type_id),
        parsed.expected_revision,
        parsed.name.strip(),
        request.state.request_id,
    )
    return success(summary(result))


@router.delete("/{type_id}")
async def delete(type_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    try:
        parsed = DeleteType.model_validate(await request_body(request))
    except ValidationError:
        raise ProtocolFailure(422, "VALIDATION_FAILED") from None
    removed = await service.delete(
        actor, identifier(type_id), parsed.delete_data, request.state.request_id
    )
    return success({"id": type_id, "deleted_records": removed})


@router.post("/batch")
async def batch(request: Request) -> JSONResponse:
    """Apply one action to several models; each item succeeds or fails on its own."""
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    try:
        parsed = BatchTypes.model_validate(await request_body(request))
    except ValidationError:
        raise ProtocolFailure(422, "VALIDATION_FAILED") from None
    ids = [identifier(value) for value in parsed.ids]
    if len(set(ids)) != len(ids):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    results: list[dict[str, object]] = []
    for item in ids:
        try:
            if parsed.action == "delete":
                removed = await service.delete(
                    actor, item, parsed.delete_data, request.state.request_id
                )
                results.append({"id": str(item), "ok": True, "deleted_records": removed})
                continue
            current = await service.get(actor, item)
            target: Literal["active", "paused"] = (
                "active" if parsed.action == "activate" else "paused"
            )
            await service.status(actor, item, current.revision, target, request.state.request_id)
            results.append({"id": str(item), "ok": True})
        except IdentityNotFound:
            results.append({"id": str(item), "ok": False, "error": "NOT_FOUND"})
        except DataPolicyChanged:
            results.append({"id": str(item), "ok": False, "error": "DATA_POLICY_CHANGED"})
        except DataTypeNotEmpty as exc:
            results.append(
                {
                    "id": str(item),
                    "ok": False,
                    "error": "DATA_TYPE_NOT_EMPTY",
                    "records": exc.records,
                }
            )
    return success({"items": results})
