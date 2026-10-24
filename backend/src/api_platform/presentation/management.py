"""Administrative session and read-only audit protocol adapters."""

from typing import cast

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse

from api_platform.application.identity_http import IdentityOperations
from api_platform.application.identity_sessions import AuthenticationCsrfFailed
from api_platform.presentation.auth import (
    bearer,
    clear_cookie,
    credential_cookie,
    operations,
    shared_transport,
    single_header,
    success,
)
from api_platform.presentation.identity import identifier, pagination

router = APIRouter(prefix="/api/v1")


@router.get("/users/{user_id}/sessions")
async def sessions(request: Request, user_id: str) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    target = identifier(user_id)
    await service.management_preflight(actor, target)
    page, size = pagination(request)
    items, total = await service.management_sessions(actor, target, page, size)
    return success(
        {
            "items": [
                {
                    "id": str(item.id),
                    "created_at": item.created_at.isoformat(),
                    "last_refreshed_at": item.last_refreshed_at.isoformat(),
                    "idle_expires_at": item.idle_expires_at.isoformat(),
                    "absolute_expires_at": item.absolute_expires_at.isoformat(),
                    "revoked_at": item.revoked_at.isoformat() if item.revoked_at else None,
                    "is_current": item.id == actor.session_id,
                }
                for item in items
            ],
            "total": total,
            "page": page,
            "page_size": size,
        }
    )


@router.delete("/users/{user_id}/sessions/{session_id}")
async def revoke(request: Request, user_id: str, session_id: str) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    target, sid = identifier(user_id), identifier(session_id)
    credential, csrf, origin = None, "", ""
    current = target == actor.user_id and sid == actor.session_id
    if current:
        origin = single_header(request, "origin")
        if origin not in service.allowed_origins:
            raise AuthenticationCsrfFailed
        credential = credential_cookie(request, service, "refresh")
        csrf = single_header(request, "x-csrf-token")
    await service.revoke_managed_session(
        actor, target, sid, credential, csrf, origin, request.state.request_id
    )
    response = success({})
    if current and not shared_transport(request):
        clear_cookie(response, service, "refresh")
        clear_cookie(response, service, "prelogin")
    return response


@router.get("/security/audit-events")
async def audit(request: Request) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    await service.management_preflight(actor, None)
    page, size = pagination(request)
    items, total = await service.security_audit(actor, page, size)
    return success(
        {
            "items": [
                {
                    "id": str(item.id),
                    "actor_id": str(item.actor_id) if item.actor_id else None,
                    "actor_type": item.actor_type,
                    "action": item.action,
                    "target_id": str(item.target_id) if item.target_id else None,
                    "outcome": item.outcome,
                    "occurred_at": item.occurred_at.isoformat(),
                    "request_id": item.request_id,
                }
                for item in items
            ],
            "total": total,
            "page": page,
            "page_size": size,
        }
    )
