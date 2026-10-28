"""Protocol-level error envelopes and request correlation; no application endpoints."""

import logging
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api_platform.application.data_claims import ClaimRequestConflict
from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_publications import PublicationConflict
from api_platform.application.data_records import DataConflict
from api_platform.application.data_routes import RouteConflict
from api_platform.application.data_states import StateConflict
from api_platform.application.data_types import DataPolicyChanged, DataTypeNotEmpty
from api_platform.application.device_tasks import TaskConflict, TaskNotFound
from api_platform.application.devices import DeviceConflict
from api_platform.application.identity_sessions import (
    AuthenticationCsrfFailed,
    AuthenticationFailed,
    AuthenticationLimiterUnavailable,
    AuthenticationRateLimited,
    AuthenticationServiceBusy,
)
from api_platform.application.identity_tokens import (
    IdentityForbidden,
    IdentityNotFound,
    IdentityPasswordChangeRequired,
    IdentityReauthenticationRequired,
)
from api_platform.application.identity_users import (
    DevicePrincipalManaged,
    IdentityConflict,
    InvalidUserRequest,
    LastAdminRequired,
)
from api_platform.domain.data_rules import DataValidationError
from api_platform.domain.identity import InvalidPassword
from api_platform.domain.task_rules import TaskUnavailableError, TaskValidationError
from api_platform.presentation.auth import ProtocolFailure, failure

logger = logging.getLogger("api_platform.http")


def identity_path(path: str) -> bool:
    return (
        path == "/api/v1/device-tasks"
        or path.startswith("/api/v1/device-tasks/")
        or path == "/api/v1/device-task-pulls"
        or path.startswith("/api/v1/device-task-pulls/")
        or path in {"/api/v1/device-heartbeats", "/api/v1/device-presence"}
        or path == "/api/v1/devices"
        or path.startswith("/api/v1/devices/")
        or path.startswith("/api/v1/auth/")
        or path == "/api/v1/me"
        or path.startswith("/api/v1/me/")
        or path.startswith("/api/v1/users/")
        or path.startswith("/api/v1/security/")
        or path in {"/api/v1/users", "/api/v1/roles"}
        or path == "/api/v1/data-types"
        or path.startswith("/api/v1/data-types/")
        or path == "/api/v1/data-records"
        or path.startswith("/api/v1/data-records/")
        or path == "/api/v1/data-publications"
        or path.startswith("/api/v1/data-publications/")
        or path == "/api/v1/data-claims"
        or path.startswith("/api/v1/data-claims/")
        or path.startswith("/api/v1/data-statistics/")
        or path.startswith("/api/v1/public/")
        or path.startswith("/api/v1/open/")
    )


def register_error_handlers(app: FastAPI) -> None:
    async def auth_error(request: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, AuthenticationLimiterUnavailable) and request.url.path.startswith(
            ("/api/v1/device-tasks", "/api/v1/device-task-pulls")
        ):
            return failure(503, "TASK_UNAVAILABLE")
        if isinstance(exc, TaskConflict):
            return failure(409, exc.code)
        if isinstance(exc, TaskNotFound):
            return failure(404, "TASK_NOT_FOUND")
        if isinstance(exc, TaskValidationError):
            return failure(422, "TASK_INVALID_REQUEST")
        if isinstance(exc, TaskUnavailableError):
            return failure(503, "TASK_UNAVAILABLE")
        if isinstance(exc, ClaimRequestConflict):
            return failure(409, "DATA_CLAIM_REQUEST_CONFLICT")
        if isinstance(exc, (DataConflict, PublicationConflict)):
            return failure(409, exc.code)
        if isinstance(exc, StateConflict):
            return failure(409, "DATA_STATE_CONFLICT")
        if isinstance(exc, DataUnavailableError):
            return failure(503, "DATA_UNAVAILABLE")
        if isinstance(exc, DataPolicyChanged):
            return failure(409, "DATA_POLICY_CHANGED")
        if isinstance(exc, DataTypeNotEmpty):
            return failure(409, "DATA_TYPE_NOT_EMPTY")
        if isinstance(exc, RouteConflict):
            return failure(409, exc.code)
        if isinstance(exc, DataValidationError):
            return failure(422, "VALIDATION_FAILED")
        if isinstance(exc, LastAdminRequired):
            return failure(409, "LAST_ADMIN_REQUIRED")
        if isinstance(exc, DevicePrincipalManaged):
            return failure(409, "DEVICE_PRINCIPAL_MANAGED")
        if isinstance(exc, DeviceConflict):
            return failure(409, exc.code)
        if isinstance(exc, IdentityConflict):
            return failure(409, "IDENTITY_CONFLICT")
        if isinstance(exc, InvalidUserRequest):
            return failure(422, "VALIDATION_FAILED")
        if isinstance(exc, InvalidPassword):
            return failure(422, "VALIDATION_FAILED")
        if isinstance(exc, IdentityPasswordChangeRequired):
            return failure(403, "AUTH_PASSWORD_CHANGE_REQUIRED")
        if isinstance(exc, IdentityReauthenticationRequired):
            return failure(403, "AUTH_REAUTH_REQUIRED")
        if isinstance(exc, IdentityForbidden):
            return failure(403, "AUTH_FORBIDDEN")
        if isinstance(exc, IdentityNotFound):
            return failure(404, "RESOURCE_NOT_FOUND")
        if isinstance(exc, ProtocolFailure):
            if exc.status == 422 and request.url.path.startswith(
                ("/api/v1/device-tasks", "/api/v1/device-task-pulls")
            ):
                return failure(422, "TASK_INVALID_REQUEST")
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
        TaskConflict,
        TaskNotFound,
        TaskValidationError,
        TaskUnavailableError,
        DataConflict,
        StateConflict,
        PublicationConflict,
        ClaimRequestConflict,
        DataUnavailableError,
        DataPolicyChanged,
        DataTypeNotEmpty,
        RouteConflict,
        DataValidationError,
        ProtocolFailure,
        AuthenticationFailed,
        AuthenticationLimiterUnavailable,
        AuthenticationRateLimited,
        IdentityForbidden,
        IdentityNotFound,
        InvalidPassword,
        IdentityConflict,
        InvalidUserRequest,
    ):
        app.add_exception_handler(error_type, auth_error)

    async def http_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, HTTPException)
        if identity_path(request.url.path):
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
        if identity_path(request.url.path):
            return failure(422, "VALIDATION_FAILED")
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
                if identity_path(scope["path"]):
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
                    if identity_path(scope["path"])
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
