"""Identity protocol adapters. Verified JWT claims supply actor and session IDs."""

from typing import cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field
from starlette.responses import JSONResponse

from api_platform.application.identity_http import IdentityOperations
from api_platform.application.identity_sessions import (
    AuthenticationCsrfFailed,
    AuthenticationFailed,
)
from api_platform.application.identity_tokens import TokenMetadata
from api_platform.presentation.auth import (
    EmptyBody,
    ProtocolFailure,
    bearer,
    body,
    clear_cookie,
    credential_cookie,
    operations,
    shared_transport,
    single_header,
    success,
)
from api_platform.presentation.client import client_ip

router = APIRouter(prefix="/api/v1")


class PasswordBody(EmptyBody):
    password: str = Field(min_length=1, max_length=128, repr=False)


class TokenBody(EmptyBody):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(min_length=1, max_length=100)
    expires_in_days: int = Field(default=30, ge=1, le=90)


class ChangePasswordBody(EmptyBody):
    current_password: str = Field(min_length=1, max_length=128, repr=False)
    new_password: str = Field(min_length=15, max_length=128, repr=False)


def identifier(value: str) -> UUID:
    try:
        result = UUID(value)
        if str(result) != value:
            raise ValueError
        return result
    except ValueError:
        raise ProtocolFailure(422, "VALIDATION_FAILED") from None


def metadata(token: TokenMetadata) -> dict[str, object]:
    return {
        "id": str(token.id),
        "user_id": str(token.user_id),
        "name": token.name,
        "created_at": token.created_at.isoformat(),
        "expires_at": token.expires_at.isoformat(),
        "created_by": str(token.created_by),
        "revoked_at": token.revoked_at.isoformat() if token.revoked_at else None,
        "scopes": sorted(token.scopes),
        "revealable": token.revealable,
    }


def json_source(request: Request) -> None:
    values = request.headers.getlist("content-type")
    if len(values) != 1 or values[0].lower() not in (
        "application/json",
        "application/json; charset=utf-8",
    ):
        raise ProtocolFailure(415, "UNSUPPORTED_MEDIA_TYPE")


def pagination(request: Request) -> tuple[int, int]:
    query = request.query_params
    if any(key not in {"page", "page_size"} or len(query.getlist(key)) != 1 for key in query):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    values = [query.get("page", "1"), query.get("page_size", "20")]
    if any(not value.isascii() or not value.isdigit() or len(value) > 9 for value in values):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    page, size = map(int, values)
    if page < 1 or not 1 <= size <= 100:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    return page, size


@router.put("/me/password")
async def change_password(request: Request) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    origin = single_header(request, "origin")
    if origin not in service.allowed_origins:
        raise AuthenticationCsrfFailed
    actor = await service.actor(bearer(request))
    credential = credential_cookie(request, service, "refresh")
    if credential is None:
        raise AuthenticationFailed
    csrf = single_header(request, "x-csrf-token")
    peer = client_ip(request)
    await service.password_preflight(actor, credential, csrf, origin, peer)
    json_source(request)
    payload = await body(request, ChangePasswordBody)
    assert isinstance(payload, ChangePasswordBody)
    await service.change_password(
        actor, credential, csrf, origin, peer, payload.current_password, payload.new_password
    )
    response = success({})
    if not shared_transport(request):
        clear_cookie(response, service, "refresh")
        clear_cookie(response, service, "prelogin")
    return response


@router.get("/me/sessions")
async def sessions(request: Request) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    page, size = pagination(request)
    items, total = await service.sessions(actor, page, size)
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


@router.delete("/me/sessions/{session_id}")
async def revoke_session(request: Request, session_id: str) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    target = identifier(session_id)
    credential, csrf, origin = None, "", ""
    if target == actor.session_id:
        origin = single_header(request, "origin")
        if origin not in service.allowed_origins:
            raise AuthenticationCsrfFailed
        credential = credential_cookie(request, service, "refresh")
        csrf = single_header(request, "x-csrf-token")
    await service.revoke_session(actor, target, credential, csrf, origin)
    response = success({})
    if target == actor.session_id and not shared_transport(request):
        clear_cookie(response, service, "refresh")
        clear_cookie(response, service, "prelogin")
    return response


@router.get("/me")
async def me(request: Request) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    return success(await service.profile(bearer(request)))


@router.post("/auth/reauthenticate")
async def reauthenticate(request: Request) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    origin = single_header(request, "origin")
    if origin not in service.allowed_origins:
        raise AuthenticationCsrfFailed
    actor = await service.actor(bearer(request))
    credential = credential_cookie(request, service, "refresh")
    if credential is None:
        raise AuthenticationFailed
    csrf = single_header(request, "x-csrf-token")
    peer = client_ip(request)
    await service.reauth_preflight(actor, credential, csrf, origin, peer)
    json_source(request)
    payload = await body(request, PasswordBody)
    assert isinstance(payload, PasswordBody)
    await service.reauth(actor, credential, csrf, origin, peer, payload.password)
    return success({})


@router.get("/users/{user_id}/tokens")
async def tokens(request: Request, user_id: str) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    page, size = pagination(request)
    items, total = await service.tokens(actor, identifier(user_id), page, size)
    return success(
        {
            "items": [metadata(item) for item in items],
            "total": total,
            "page": page,
            "page_size": size,
        }
    )


@router.post("/users/{user_id}/tokens")
async def issue(request: Request, user_id: str) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    target = identifier(user_id)
    json_source(request)
    payload = await body(request, TokenBody)
    assert isinstance(payload, TokenBody)
    if not payload.name.strip() or len(set(payload.scopes)) != len(payload.scopes):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    issued = await service.issue(
        actor,
        target,
        payload.name,
        frozenset(payload.scopes),
        payload.expires_in_days,
        request.state.request_id,
    )
    return JSONResponse(
        {
            "code": 201,
            "message": "success",
            "data": {**metadata(issued.metadata), "token": issued.token},
        },
        status_code=201,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/users/{user_id}/tokens/{token_id}/secret")
async def reveal(request: Request, user_id: str, token_id: str) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    value = await service.reveal(
        actor, identifier(user_id), identifier(token_id), request.state.request_id
    )
    return JSONResponse(
        {"code": 200, "message": "success", "data": {"token": value}},
        headers={"Cache-Control": "no-store"},
    )


@router.delete("/users/{user_id}/tokens/{token_id}")
async def revoke(request: Request, user_id: str, token_id: str) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    await service.revoke(actor, identifier(user_id), identifier(token_id), request.state.request_id)
    return success({})
