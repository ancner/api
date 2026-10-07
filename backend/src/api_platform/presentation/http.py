"""Protocol-level error envelopes and request correlation; no application endpoints."""

import logging
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api_platform.application.identity_sessions import (
    AuthenticationCsrfFailed,
    AuthenticationFailed,
    AuthenticationLimiterUnavailable,
    AuthenticationRateLimited,
    AuthenticationServiceBusy,
)
from api_platform.presentation.auth import ProtocolFailure, failure

logger = logging.getLogger("api_platform.http")


def register_error_handlers(app: FastAPI) -> None:
    async def auth_error(request: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, ProtocolFailure):
            return failure(exc.status, exc.code)
        if isinstance(exc, AuthenticationCsrfFailed):
            return failure(403, "AUTH_CSRF_INVALID")
        if isinstance(exc, AuthenticationFailed):
            return failure(401, "AUTH_INVALID")
        if isinstance(exc, AuthenticationRateLimited):
            return failure(429, "RATE_LIMITED")
        if isinstance(exc, AuthenticationServiceBusy):
            return failure(503, "SERVICE_BUSY")
        return failure(503, "AUTH_UNAVAILABLE")

    for error_type in (
        ProtocolFailure,
        AuthenticationFailed,
        AuthenticationLimiterUnavailable,
        AuthenticationRateLimited,
    ):
        app.add_exception_handler(error_type, auth_error)

    async def http_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, HTTPException)
        if request.url.path.startswith("/api/v1/auth/"):
            response = failure(exc.status_code, "REQUEST_REJECTED")
            if exc.headers:
                response.headers.update(exc.headers)
            return response
        return JSONResponse(
            {"code": exc.status_code, "message": "Request rejected", "data": None},
            status_code=exc.status_code,
            headers=exc.headers,
        )

    async def validation_error(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            {"code": 422, "message": "Request validation failed", "data": None}, status_code=422
        )

    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(RequestValidationError, validation_error)


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        started = False
        status = 500
        before = perf_counter()

        async def send_with_id(message: Message) -> None:
            nonlocal started, status
            if message["type"] == "http.response.start":
                started = True
                status = message["status"]
                headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() != b"x-request-id"
                ]
                if scope["path"].startswith("/api/v1/auth/"):
                    headers = [(k, v) for k, v in headers if k.lower() != b"cache-control"]
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": [*headers, (b"x-request-id", request_id.encode())]}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception:
            logger.error(
                "request_failed",
                extra={"event": "request_failed", "request_id": request_id},
                exc_info=True,
            )
            if started:
                raise
            response = JSONResponse(
                {
                    "code": 500,
                    "message": "Internal server error",
                    "data": {"error_code": "INTERNAL_ERROR"}
                    if scope["path"].startswith("/api/v1/auth/")
                    else None,
                },
                status_code=500,
            )
            await response(scope, receive, send_with_id)
        finally:
            logger.info(
                "request_completed",
                extra={
                    "event": "request_completed",
                    "request_id": request_id,
                    "status_code": status,
                    "duration_ms": round((perf_counter() - before) * 1000, 2),
                },
            )
