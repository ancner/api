"""Identity HTTP adapter; application operations own authentication and transactions."""

import json
import re
from datetime import UTC, datetime
from http.cookies import CookieError, SimpleCookie
from typing import cast

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.responses import JSONResponse

from api_platform.application.auth_http import AuthOperations
from api_platform.application.identity_sessions import (
    AuthenticationCsrfFailed,
    AuthenticationFailed,
    AuthenticationLimiterUnavailable,
    AuthenticationRateLimited,
    AuthenticationServiceBusy,
    SessionTokens,
    SessionUser,
)
from api_platform.presentation.client import client_ip

router = APIRouter(prefix="/api/v1/auth")


class ProtocolFailure(Exception):
    def __init__(self, status: int, code: str) -> None:
        self.status, self.code = status, code
        super().__init__(code)


class EmptyBody(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class LoginBody(EmptyBody):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=128, repr=False)


def failure(status: int, code: str) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if status == 429:
        # A conservative bound covering the username failure window as well as IP limits.
        headers["Retry-After"] = "900"
    return JSONResponse(
        {"code": status, "message": "Request rejected", "data": {"error_code": code}},
        status_code=status,
        headers=headers,
    )


def operations(request: Request) -> AuthOperations:
    service = getattr(request.app.state, "authentication", None)
    if service is None:
        raise AuthenticationLimiterUnavailable
    origin = request.scope.get("api_platform.verified_origin")
    if origin is not None:
        service = service.for_origin(origin)
    return cast(AuthOperations, service)


def shared_transport(request: Request) -> bool:
    """Only the validated port-only appliance scope can opt into shared secrets."""
    modes = request.headers.getlist("x-session-transport")
    origin = request.scope.get("api_platform.verified_origin", "")
    enabled = request.scope.get("api_platform.request_host") is True
    if len(modes) > 1 or (modes and modes[0] not in {"cookie", "shared"}):
        raise ProtocolFailure(400, "AUTH_TRANSPORT_INVALID")
    shared = modes == ["shared"]
    if shared and (not enabled or not origin.startswith("http://")):
        raise ProtocolFailure(400, "AUTH_TRANSPORT_INVALID")
    if enabled and origin.startswith("http://") and not shared:
        raise ProtocolFailure(400, "AUTH_TRANSPORT_INVALID")
    if not shared and any(
        request.headers.getlist(name) for name in ("x-refresh-token", "x-prelogin-token")
    ):
        raise ProtocolFailure(400, "AUTH_TRANSPORT_INVALID")
    return shared


def single_header(request: Request, name: str, *, required: bool = True) -> str:
    values = request.headers.getlist(name)
    if len(values) != 1 or not values[0]:
        if not values and not required:
            return ""
        raise ProtocolFailure(403, "AUTH_CSRF_INVALID")
    return values[0]


def cookie_name(service: AuthOperations, kind: str) -> str:
    prefix = "" if service.development_cookie_insecure else "__Host-"
    return prefix + "api_" + kind


def credential_cookie(request: Request, service: AuthOperations, kind: str) -> str | None:
    if shared_transport(request):
        name = "x-prelogin-token" if kind == "prelogin" else "x-refresh-token"
        other = "x-refresh-token" if kind == "prelogin" else "x-prelogin-token"
        if request.headers.getlist(other):
            raise ProtocolFailure(400, "AUTH_TRANSPORT_INVALID")
        values = request.headers.getlist(name)
        if not values:
            return None
        pattern = (
            r"[A-Za-z0-9_-]{43}"
            if kind == "prelogin"
            else (
                r"rfr1\.[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-"
                r"[a-f0-9]{4}-[a-f0-9]{12}\.[A-Za-z0-9_-]{43}"
            )
        )
        if len(values) != 1 or not re.fullmatch(pattern, values[0]):
            raise AuthenticationFailed
        return values[0]
    target = cookie_name(service, kind)
    found: list[str] = []
    for header in request.headers.getlist("cookie"):
        for part in header.split(";"):
            if part.strip().partition("=")[0] == target:
                cookie = SimpleCookie()
                try:
                    cookie.load(part.strip())
                except CookieError:
                    raise AuthenticationFailed from None
                if target not in cookie:
                    raise AuthenticationFailed
                found.append(cookie[target].value)
    if len(found) > 1 or (found and not found[0]):
        raise AuthenticationFailed
    return found[0] if found else None


def set_cookie(
    response: JSONResponse, service: AuthOperations, kind: str, value: str, seconds: int
) -> None:
    response.set_cookie(
        cookie_name(service, kind),
        value,
        max_age=max(0, seconds),
        secure=not service.development_cookie_insecure,
        httponly=True,
        samesite="strict",
        path="/",
    )


def clear_cookie(response: JSONResponse, service: AuthOperations, kind: str) -> None:
    response.delete_cookie(
        cookie_name(service, kind),
        path="/",
        secure=not service.development_cookie_insecure,
        httponly=True,
        samesite="strict",
    )


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Ambiguous JSON")
        result[key] = value
    return result


def _constant(_: str) -> object:
    raise ValueError("Invalid JSON")


async def body(request: Request, model: type[EmptyBody]) -> EmptyBody:
    lengths = request.headers.getlist("content-length")
    if lengths:
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
            raise ProtocolFailure(422, "VALIDATION_FAILED")
        if len(lengths[0]) > 10 or int(lengths[0]) > 16384:
            raise ProtocolFailure(413, "REQUEST_TOO_LARGE")
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > 16384:
            raise ProtocolFailure(413, "REQUEST_TOO_LARGE")
        chunks.extend(chunk)
    try:
        decoded = json.loads(
            chunks.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant
        )
        return model.model_validate(decoded)
    except (ValueError, UnicodeError, ValidationError, RecursionError):
        raise ProtocolFailure(422, "VALIDATION_FAILED") from None


def source(request: Request, service: AuthOperations) -> str:
    origin = single_header(request, "origin")
    if origin not in service.allowed_origins:
        raise AuthenticationCsrfFailed
    if request.headers.getlist("authorization"):
        raise AuthenticationFailed
    content_type = single_header(request, "content-type")
    if content_type.lower() not in ("application/json", "application/json; charset=utf-8"):
        raise ProtocolFailure(415, "UNSUPPORTED_MEDIA_TYPE")
    return origin


def success(data: object) -> JSONResponse:
    return JSONResponse(
        {"code": 200, "message": "success", "data": data}, headers={"Cache-Control": "no-store"}
    )


def token_response(
    tokens: SessionTokens, service: AuthOperations, csrf: str | None = None, *, shared: bool = False
) -> JSONResponse:
    data: dict[str, object] = {
        "access_token": tokens.access_token,
        "token_type": "Bearer",
        "expires_in": 600,
        "must_change_password": tokens.must_change_password,
    }
    if csrf is not None:
        data["csrf_token"] = csrf
    if shared:
        data.update(
            transport="shared",
            refresh_token=tokens.refresh_token,
            refresh_expires_at=tokens.refresh_expires_at.isoformat(),
        )
        return success(data)
    response = success(data)
    seconds = int((tokens.refresh_expires_at - datetime.now(UTC)).total_seconds())
    set_cookie(response, service, "refresh", tokens.refresh_token, seconds)
    return response


async def execute(request: Request, kind: str) -> JSONResponse:
    service: AuthOperations | None = None
    shared = False
    try:
        service = operations(request)
        shared = shared_transport(request)
        origin = source(request, service)
        if kind == "context":
            if single_header(request, "x-csrf-bootstrap") != "1":
                raise AuthenticationCsrfFailed
            await body(request, EmptyBody)
            context = await service.context(credential_cookie(request, service, "refresh"), origin)
            data: dict[str, object] = {
                "csrf_token": context.csrf_token,
                "expires_in": context.expires_in,
            }
            if shared:
                data["transport"] = "shared"
                if context.prelogin_token:
                    data["prelogin_token"] = context.prelogin_token
                return success(data)
            response = success(data)
            if context.prelogin_token:
                set_cookie(
                    response, service, "prelogin", context.prelogin_token, context.expires_in
                )
            return response
        credential = credential_cookie(
            request, service, "prelogin" if kind == "login" else "refresh"
        )
        csrf = single_header(request, "x-csrf-token")
        if credential is None:
            raise AuthenticationCsrfFailed if kind == "login" else AuthenticationFailed
        peer = client_ip(request)
        await service.preflight(kind, credential, csrf, origin, peer)
        payload = await body(request, LoginBody if kind == "login" else EmptyBody)
        if kind == "login":
            assert isinstance(payload, LoginBody)
            tokens, csrf = await service.login(
                payload.username, payload.password, credential, csrf, origin, peer
            )
            response = token_response(tokens, service, csrf, shared=shared)
            if not shared:
                clear_cookie(response, service, "prelogin")
        elif kind == "refresh":
            response = token_response(
                await service.refresh(credential, csrf, origin, peer, ip_limit_checked=True),
                service,
                shared=shared,
            )
        else:
            await service.logout(credential, csrf, origin)
            response = success({})
            if not shared:
                clear_cookie(response, service, "refresh")
                clear_cookie(response, service, "prelogin")
        return response
    except AuthenticationCsrfFailed:
        return failure(403, "AUTH_CSRF_INVALID")
    except AuthenticationFailed:
        response = failure(401, "AUTH_INVALID")
        if service is not None and not shared:
            clear_cookie(response, service, "prelogin" if kind == "login" else "refresh")
        return response
    except AuthenticationRateLimited:
        return failure(429, "RATE_LIMITED")
    except AuthenticationServiceBusy:
        return failure(503, "SERVICE_BUSY")
    except AuthenticationLimiterUnavailable:
        return failure(503, "AUTH_UNAVAILABLE")
    except ProtocolFailure as error:
        return failure(error.status, error.code)


@router.post("/context")
async def context(request: Request) -> JSONResponse:
    return await execute(request, "context")


@router.post("/login")
async def login(request: Request) -> JSONResponse:
    return await execute(request, "login")


@router.post("/refresh")
async def refresh(request: Request) -> JSONResponse:
    return await execute(request, "refresh")


@router.post("/logout")
async def logout(request: Request) -> JSONResponse:
    return await execute(request, "logout")


async def require_access_user(request: Request) -> SessionUser:
    """JWT authentication plus current database state; RBAC remains a separate boundary."""
    return await operations(request).authenticate(bearer(request))


def bearer(request: Request) -> str:
    values = request.headers.getlist("authorization")
    if len(values) != 1 or len(values[0]) > 8192:
        raise AuthenticationFailed
    parts = values[0].split(" ")
    if (
        len(parts) != 2
        or parts[0].lower() != "bearer"
        or not parts[1]
        or any(character.isspace() for character in parts[1])
    ):
        raise AuthenticationFailed
    return parts[1]


async def require_unrestricted_user(request: Request) -> SessionUser:
    """Business/admin adapters must use this guard in addition to their RBAC checks."""
    user = await require_access_user(request)
    if user.must_change_password:
        raise ProtocolFailure(403, "AUTH_PASSWORD_CHANGE_REQUIRED")
    return user
