"""Single-object ingestion. Never echo payload, fingerprint, nonce, ciphertext or keys."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Protocol, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field, JsonValue, ValidationError
from starlette.responses import JSONResponse

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_queries import RecordFilter
from api_platform.application.data_records import RecordMetadata
from api_platform.application.data_states import STATUSES, Status
from api_platform.application.data_types import DataActor
from api_platform.domain.data_rules import Json
from api_platform.presentation.auth import EmptyBody, ProtocolFailure, bearer, success
from api_platform.presentation.data_types import request_body
from api_platform.presentation.identity import identifier

router = APIRouter(prefix="/api/v1/data-records")


class RecordOperations(Protocol):
    async def actor(self, bearer: str) -> DataActor: ...
    async def preflight(self, actor: DataActor) -> None: ...
    async def page(
        self, actor: DataActor, filters: RecordFilter
    ) -> tuple[list[RecordMetadata], int]: ...
    async def get(self, actor: DataActor, identifier: UUID) -> RecordMetadata: ...
    async def payload(
        self, actor: DataActor, identifier: UUID, request_id: str
    ) -> dict[str, Json]: ...
    async def submit(
        self,
        actor: DataActor,
        type_id: UUID,
        submission_id: UUID,
        payload: dict[str, Json],
        request_id: str,
    ) -> RecordMetadata: ...


class SubmitRecord(EmptyBody):
    type_id: str = Field(min_length=36, max_length=36)
    submission_id: str = Field(min_length=36, max_length=36)
    payload: dict[str, JsonValue] = Field(repr=False)


def summary(value: RecordMetadata) -> dict[str, object]:
    return {
        "id": str(value.id),
        "seq": value.seq,
        "type_id": str(value.type_id),
        "owner_id": str(value.owner_id),
        "submission_id": str(value.submission_id),
        "created_at": value.created_at.isoformat(),
        "projection": value.projection,
        "status": value.status,
    }


def operations(request: Request) -> RecordOperations:
    service = getattr(request.app.state, "data_records", None)
    if service is None:
        raise DataUnavailableError()
    return cast(RecordOperations, service)


def record_filter(request: Request) -> RecordFilter:
    query = request.query_params
    fields = {
        "page",
        "page_size",
        "type_id",
        "owner_id",
        "submission_id",
        "created_from",
        "created_to",
        "status",
        "q",
        "route_id",
        "where",
        "order",
    }
    if any(key not in fields or len(query.getlist(key)) != 1 for key in query):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    values = [query.get("page", "1"), query.get("page_size", "20")]
    if any(not v.isascii() or not v.isdigit() or len(v) > 9 for v in values):
        raise ProtocolFailure(422, "VALIDATION_FAILED")

    def uuid(name: str) -> UUID | None:
        return identifier(query[name]) if name in query else None

    def timestamp(name: str) -> datetime | None:
        if name not in query:
            return None
        value = query[name]
        try:
            if not 20 <= len(value) <= 40 or "T" not in value:
                raise ValueError
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError
            return parsed.astimezone(UTC)
        except (ValueError, OverflowError):
            raise ProtocolFailure(422, "VALIDATION_FAILED") from None

    status = cast(Status | None, query.get("status"))
    if status is not None and status not in STATUSES:
        raise ProtocolFailure(422, "VALIDATION_FAILED")

    base = RecordFilter(
        int(values[0]),
        int(values[1]),
        uuid("type_id"),
        uuid("owner_id"),
        uuid("submission_id"),
        timestamp("created_from"),
        timestamp("created_to"),
        status,
    )
    order = query.get("order", "asc")
    search = query.get("q")
    if order not in {"asc", "desc"} or (search is not None and not 1 <= len(search) <= 100):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    where: list[tuple[str, str | int | float | bool]] = []
    if "where" in query:
        try:
            raw = json.loads(query["where"]) if len(query["where"]) <= 2000 else None
        except ValueError:
            raw = None
        if not isinstance(raw, dict) or not 1 <= len(raw) <= 4:
            raise ProtocolFailure(422, "VALIDATION_FAILED")
        where = [(str(key), value) for key, value in raw.items()]  # validated below
    filters = replace(
        base,
        search=search,
        route_id=uuid("route_id"),
        descending=order == "desc",
        where=tuple(where),
    )
    filters.validate()
    return filters


@router.get("")
async def catalogue(request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    filters = record_filter(request)
    values, total = await service.page(actor, filters)
    return success(
        {
            "items": [summary(value) for value in values],
            "total": total,
            "page": filters.page,
            "page_size": filters.page_size,
        }
    )


@router.get("/{record_id}")
async def detail(record_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    return success(summary(await service.get(actor, identifier(record_id))))


@router.get("/{record_id}/payload")
async def original(record_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    return success(await service.payload(actor, identifier(record_id), request.state.request_id))


@router.post("")
async def submit(request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    try:
        parsed = SubmitRecord.model_validate(await request_body(request))
    except ValidationError:
        raise ProtocolFailure(422, "VALIDATION_FAILED") from None
    submission_id = identifier(parsed.submission_id)
    if submission_id.version != 4:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    result = await service.submit(
        actor,
        identifier(parsed.type_id),
        submission_id,
        parsed.payload,
        request.state.request_id,
    )
    return JSONResponse(
        {"code": 201, "message": "success", "data": summary(result)}, status_code=201
    )
