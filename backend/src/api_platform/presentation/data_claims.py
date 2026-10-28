"""Bearer-only single claims, self history and independently authorized original payload."""

from typing import Literal, Protocol, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field
from starlette.responses import JSONResponse

from api_platform.application.data_claims import ClaimFilter, ClaimResult
from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_states import Order, StatusChange
from api_platform.application.data_types import DataActor
from api_platform.domain.data_rules import Json
from api_platform.presentation.auth import EmptyBody, ProtocolFailure, bearer, body, success
from api_platform.presentation.identity import identifier, json_source

router = APIRouter(prefix="/api/v1/data-claims")


class ClaimOperations(Protocol):
    async def actor(self, bearer: str) -> DataActor: ...
    async def preflight(self, actor: DataActor) -> None: ...
    async def allocate(
        self,
        actor: DataActor,
        type_id: UUID,
        request_id: UUID,
        correlation_id: str,
        order: Order | None = None,
    ) -> tuple[ClaimResult, bool]: ...
    async def report(
        self,
        actor: DataActor,
        claim_id: UUID,
        result: Literal["succeeded", "released"],
        correlation_id: str,
    ) -> StatusChange: ...
    async def page(
        self, actor: DataActor, filters: ClaimFilter
    ) -> tuple[list[ClaimResult], int]: ...
    async def get(self, actor: DataActor, identifier: UUID) -> ClaimResult: ...
    async def payload(
        self, actor: DataActor, identifier: UUID, request_id: str
    ) -> dict[str, Json]: ...


class ClaimBody(EmptyBody):
    type_id: str = Field(min_length=36, max_length=36)
    request_id: str = Field(min_length=36, max_length=36)
    # Overrides the model's default order for this claim only.
    order: Order | None = None


class ResultBody(EmptyBody):
    result: Literal["succeeded", "released"]


def operations(request: Request) -> ClaimOperations:
    value = getattr(request.app.state, "data_claims", None)
    if value is None:
        raise DataUnavailableError()
    return cast(ClaimOperations, value)


def summary(value: ClaimResult) -> dict[str, object]:
    return dict(
        id=str(value.id),
        request_id=str(value.request_id),
        type_id=str(value.type_id),
        outcome=value.outcome,
        record_id=str(value.record_id) if value.record_id else None,
        created_at=value.created_at.isoformat(),
    )


def filters(request: Request) -> ClaimFilter:
    query = request.query_params
    if any(
        key not in {"page", "page_size", "request_id", "type_id"} or len(query.getlist(key)) != 1
        for key in query
    ):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    values = [query.get("page", "1"), query.get("page_size", "20")]
    if any(not value.isascii() or not value.isdigit() or len(value) > 9 for value in values):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    result = ClaimFilter(
        int(values[0]),
        int(values[1]),
        identifier(query["request_id"]) if "request_id" in query else None,
        identifier(query["type_id"]) if "type_id" in query else None,
    )
    result.validate()
    return result


@router.post("")
async def allocate(request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    json_source(request)
    parsed = cast(ClaimBody, await body(request, ClaimBody))
    type_id, request_id = identifier(parsed.type_id), identifier(parsed.request_id)
    if type_id.version != 4 or request_id.version != 4:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    result, created = await service.allocate(
        actor, type_id, request_id, request.state.request_id, parsed.order
    )
    status = 201 if created else 200
    return JSONResponse(
        dict(code=status, message="success", data=summary(result)), status_code=status
    )


@router.post("/{claim_id}/result")
async def report(claim_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    json_source(request)
    parsed = cast(ResultBody, await body(request, ResultBody))
    change = await service.report(
        actor, identifier(claim_id), parsed.result, request.state.request_id
    )
    return success(
        {
            "record_id": str(change.record_id),
            "type_id": str(change.type_id),
            "previous": change.previous,
            "status": change.current,
        }
    )


@router.get("")
async def catalogue(request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    selected = filters(request)
    values, total = await service.page(actor, selected)
    return success(
        dict(
            items=[summary(value) for value in values],
            total=total,
            page=selected.page,
            page_size=selected.page_size,
        )
    )


@router.get("/{claim_id}")
async def detail(claim_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    return success(summary(await service.get(actor, identifier(claim_id))))


@router.get("/{claim_id}/payload")
async def original(claim_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    return success(await service.payload(actor, identifier(claim_id), request.state.request_id))
