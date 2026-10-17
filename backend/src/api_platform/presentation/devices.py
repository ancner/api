"""Strict device transport; application services own authorization and lifecycle."""

from typing import Literal, Protocol, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field
from starlette.responses import JSONResponse

from api_platform.application.devices import Device
from api_platform.application.identity_sessions import AuthenticationLimiterUnavailable
from api_platform.application.identity_tokens import ActorReference
from api_platform.presentation.auth import EmptyBody, ProtocolFailure, bearer, body, success
from api_platform.presentation.identity import identifier, json_source

router = APIRouter(prefix="/api/v1/devices")


class DeviceOperations(Protocol):
    async def actor(self, value: str) -> ActorReference: ...
    async def preflight(self, actor: ActorReference, *, write: bool) -> None: ...
    async def page(
        self, actor: ActorReference, page: int, size: int, code: str | None, status: str | None
    ) -> tuple[list[Device], int]: ...
    async def get(self, actor: ActorReference, target: UUID) -> Device: ...
    async def create(
        self, actor: ActorReference, code: str, name: str, request_id: str
    ) -> Device: ...
    async def change(
        self,
        actor: ActorReference,
        target: UUID,
        expected: int,
        value: str,
        *,
        status: bool,
        request_id: str,
    ) -> Device: ...


class CreateDevice(EmptyBody):
    code: str = Field(min_length=3, max_length=64)
    name: str = Field(min_length=1, max_length=100)


class RenameDevice(EmptyBody):
    name: str = Field(min_length=1, max_length=100)
    expected_revision: int = Field(ge=1, le=2147483647)


class StatusDevice(EmptyBody):
    status: Literal["active", "disabled"]
    expected_revision: int = Field(ge=1, le=2147483647)


def operations(request: Request) -> DeviceOperations:
    service = getattr(request.app.state, "devices", None)
    if service is None:
        raise AuthenticationLimiterUnavailable()
    return cast(DeviceOperations, service)


def summary(device: Device) -> dict[str, object]:
    return dict(
        id=str(device.id),
        subject_id=str(device.id),
        code=device.code,
        name=device.name,
        status=device.status,
        revision=device.revision,
        created_by=str(device.created_by),
        created_at=device.created_at.isoformat(),
        updated_at=device.updated_at.isoformat(),
    )


def device_id(value: str) -> UUID:
    result = identifier(value)
    if result.version != 4:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    return result


def no_query(request: Request) -> None:
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")


@router.get("")
async def catalogue(request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor, write=False)
    query = request.query_params
    if any(
        key not in {"page", "page_size", "code", "status"} or len(query.getlist(key)) != 1
        for key in query
    ):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    numbers = [query.get("page", "1"), query.get("page_size", "20")]
    if any(not text.isascii() or not text.isdigit() or len(text) > 9 for text in numbers):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    page, size = map(int, numbers)
    values, total = await service.page(actor, page, size, query.get("code"), query.get("status"))
    return success(
        dict(items=[summary(value) for value in values], total=total, page=page, page_size=size)
    )


@router.get("/{target}")
async def detail(target: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor, write=False)
    no_query(request)
    return success(summary(await service.get(actor, device_id(target))))


@router.post("")
async def create(request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor, write=True)
    no_query(request)
    json_source(request)
    parsed = await body(request, CreateDevice)
    assert isinstance(parsed, CreateDevice)
    value = await service.create(actor, parsed.code, parsed.name, request.state.request_id)
    return JSONResponse(
        {"code": 201, "message": "success", "data": summary(value)}, status_code=201
    )


@router.put("/{target}")
async def rename(target: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor, write=True)
    no_query(request)
    json_source(request)
    key = device_id(target)
    parsed = await body(request, RenameDevice)
    assert isinstance(parsed, RenameDevice)
    return success(
        summary(
            await service.change(
                actor,
                key,
                parsed.expected_revision,
                parsed.name,
                status=False,
                request_id=request.state.request_id,
            )
        )
    )


@router.put("/{target}/status")
async def status(target: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor, write=True)
    no_query(request)
    json_source(request)
    key = device_id(target)
    parsed = await body(request, StatusDevice)
    assert isinstance(parsed, StatusDevice)
    return success(
        summary(
            await service.change(
                actor,
                key,
                parsed.expected_revision,
                parsed.status,
                status=True,
                request_id=request.state.request_id,
            )
        )
    )
