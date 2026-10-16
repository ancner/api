"""Strict publication metadata transport; never return payload or identity fingerprints."""

from typing import Protocol, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field
from starlette.responses import JSONResponse

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_publications import (
    Publication,
    PublicationFilter,
    PublicationStatus,
)
from api_platform.application.data_types import DataActor
from api_platform.presentation.auth import EmptyBody, ProtocolFailure, bearer, body, success
from api_platform.presentation.identity import identifier, json_source

router = APIRouter(prefix="/api/v1/data-publications")


class PublicationOperations(Protocol):
    async def actor(self, bearer: str) -> DataActor: ...
    async def preflight(self, actor: DataActor) -> None: ...
    async def page(
        self, actor: DataActor, filters: PublicationFilter
    ) -> tuple[list[Publication], int]: ...
    async def get(self, actor: DataActor, identifier: UUID) -> Publication: ...
    async def set_status(
        self,
        actor: DataActor,
        identifier: UUID,
        expected: int,
        target: PublicationStatus,
        request_id: str,
    ) -> tuple[Publication, bool]: ...


class PublicationBody(EmptyBody):
    expected_revision: int = Field(ge=0, le=2147483647)
    status: PublicationStatus


def operations(request: Request) -> PublicationOperations:
    value = getattr(request.app.state, "data_publications", None)
    if value is None:
        raise DataUnavailableError()
    return cast(PublicationOperations, value)


def summary(value: Publication) -> dict[str, object]:
    return dict(
        record_id=str(value.record_id),
        type_id=str(value.type_id),
        status=value.status,
        revision=value.revision,
        created_at=value.created_at.isoformat(),
        updated_at=value.updated_at.isoformat(),
    )


def filters(request: Request) -> PublicationFilter:
    query = request.query_params
    if any(
        key not in {"page", "page_size", "type_id", "status"} or len(query.getlist(key)) != 1
        for key in query
    ):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    values = [query.get("page", "1"), query.get("page_size", "20")]
    if any(not value.isascii() or not value.isdigit() or len(value) > 9 for value in values):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    if query.get("status") not in {None, "published", "withdrawn"}:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    result = PublicationFilter(
        int(values[0]),
        int(values[1]),
        identifier(query["type_id"]) if "type_id" in query else None,
        cast(PublicationStatus | None, query.get("status")),
    )
    result.validate()
    return result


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


@router.get("/{record_id}")
async def detail(record_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    return success(summary(await service.get(actor, identifier(record_id))))


@router.put("/{record_id}")
async def set_status(record_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.preflight(actor)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    json_source(request)
    parsed = cast(PublicationBody, await body(request, PublicationBody))
    result, created = await service.set_status(
        actor,
        identifier(record_id),
        parsed.expected_revision,
        parsed.status,
        request.state.request_id,
    )
    status = 201 if created else 200
    return JSONResponse(
        dict(code=status, message="success", data=summary(result)), status_code=status
    )
