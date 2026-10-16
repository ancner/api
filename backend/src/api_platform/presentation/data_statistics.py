"""Bounded UTC statistic transport, independently registered by existing feature flags."""

from datetime import UTC, datetime
from typing import Literal, Protocol, cast

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_statistics import (
    StatisticFilter,
    StatisticKind,
    StatisticSnapshot,
)
from api_platform.application.data_types import DataActor
from api_platform.presentation.auth import ProtocolFailure, bearer, success
from api_platform.presentation.identity import identifier

records_router = APIRouter(prefix="/api/v1/data-statistics")
claims_router = APIRouter(prefix="/api/v1/data-statistics")


class StatisticOperations(Protocol):
    async def actor(self, bearer: str) -> DataActor: ...
    async def query(
        self, actor: DataActor, kind: StatisticKind, filters: StatisticFilter
    ) -> tuple[StatisticSnapshot, Literal["self", "all"]]: ...


def statistic_filter(request: Request, kind: StatisticKind) -> StatisticFilter:
    query = request.query_params
    allowed = {"created_from", "created_to", "type_id"} | (
        {"owner_id"} if kind == "records" else set()
    )
    if any(key not in allowed or len(query.getlist(key)) != 1 for key in query):
        raise ProtocolFailure(422, "VALIDATION_FAILED")

    def timestamp(name: str) -> datetime:
        value = query.get(name, "")
        try:
            if not 20 <= len(value) <= 40 or "T" not in value:
                raise ValueError
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError
            return parsed.astimezone(UTC)
        except (ValueError, OverflowError):
            raise ProtocolFailure(422, "VALIDATION_FAILED") from None

    result = StatisticFilter(
        timestamp("created_from"),
        timestamp("created_to"),
        identifier(query["type_id"]) if "type_id" in query else None,
        identifier(query["owner_id"]) if "owner_id" in query else None,
    )
    result.validate(kind)
    return result


async def statistics(request: Request, kind: StatisticKind) -> JSONResponse:
    service = cast(StatisticOperations | None, getattr(request.app.state, "data_statistics", None))
    if service is None:
        raise DataUnavailableError()
    actor = await service.actor(bearer(request))
    filters = statistic_filter(request, kind)
    result, scope = await service.query(actor, kind, filters)
    return success(
        dict(
            scope=scope,
            created_from=filters.created_from.isoformat(),
            created_to=filters.created_to.isoformat(),
            as_of=result.as_of.astimezone(UTC).isoformat(),
            counts=result.counts,
        )
    )


@records_router.get("/records")
async def records(request: Request) -> JSONResponse:
    return await statistics(request, "records")


@claims_router.get("/publications")
async def publications(request: Request) -> JSONResponse:
    return await statistics(request, "publications")


@claims_router.get("/claims")
async def claims(request: Request) -> JSONResponse:
    return await statistics(request, "claims")
