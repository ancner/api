"""Two bounded observation contracts; no telemetry business rules in routes."""

from datetime import datetime
from typing import Protocol, cast
from uuid import UUID

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse

from api_platform.application.device_presence import HeartbeatActor, PresenceSnapshot
from api_platform.application.identity_sessions import AuthenticationLimiterUnavailable
from api_platform.application.identity_tokens import ActorReference
from api_platform.presentation.auth import EmptyBody, ProtocolFailure, bearer, body, success
from api_platform.presentation.devices import device_id, no_query
from api_platform.presentation.identity import json_source

router = APIRouter(prefix="/api/v1")


class PresenceOperations(Protocol):
    heartbeat_interval_seconds: int
    offline_after_seconds: int

    async def machine(self, value: str) -> HeartbeatActor: ...
    async def human(self, value: str) -> ActorReference: ...
    async def heartbeat(self, actor: HeartbeatActor) -> datetime: ...
    async def snapshot(
        self, actor: ActorReference, identifiers: list[UUID]
    ) -> PresenceSnapshot: ...


def operations(request: Request) -> PresenceOperations:
    service = getattr(request.app.state, "device_presence", None)
    if service is None:
        raise AuthenticationLimiterUnavailable()
    return cast(PresenceOperations, service)


@router.post("/device-heartbeats")
async def heartbeat(request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.machine(bearer(request))
    no_query(request)
    json_source(request)
    await body(request, EmptyBody)
    recent = await service.heartbeat(actor)
    return success(
        dict(
            device_id=str(actor.user_id),
            last_heartbeat_at=recent.isoformat(),
            heartbeat_interval_seconds=service.heartbeat_interval_seconds,
            offline_after_seconds=service.offline_after_seconds,
        )
    )


@router.get("/device-presence")
async def snapshot(request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.human(bearer(request))
    values = request.query_params.getlist("device_id")
    if any(key != "device_id" for key in request.query_params) or not 1 <= len(values) <= 20:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    async for chunk in request.stream():
        if chunk:
            raise ProtocolFailure(422, "VALIDATION_FAILED")
    identifiers = [device_id(value) for value in values]
    if len(set(identifiers)) != len(identifiers):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    result = await service.snapshot(actor, identifiers)
    return success(
        dict(
            items=[
                dict(
                    device_id=str(key),
                    state=value.state,
                    last_heartbeat_at=value.last_heartbeat_at.isoformat()
                    if value.last_heartbeat_at is not None
                    else None,
                    reason=value.reason,
                )
                for key, value in result.items
            ],
            checked_at=result.checked_at.isoformat(),
            heartbeat_interval_seconds=service.heartbeat_interval_seconds,
            offline_after_seconds=service.offline_after_seconds,
        )
    )
