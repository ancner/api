"""ASGI deployment boundary, setup protocol adapter and compiled SPA delivery."""

import asyncio
import inspect
import ipaddress
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import JSONResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api_platform.bootstrap.app import create_app as business_app
from appliance.configuration import load
from appliance.origins import verified_origin
from appliance.setup_service import SetupFailure, SetupService
from appliance.storage import read, require


def failure(status: int, code: str) -> JSONResponse:
    return JSONResponse(
        dict(code=status, message="Request rejected", data={"error_code": code}),
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def success(data: object) -> JSONResponse:
    return JSONResponse(
        dict(code=200, message="success", data=data), headers={"Cache-Control": "no-store"}
    )


class SetupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    setup_code: SecretStr = Field(min_length=32, max_length=256)
    username: str = Field(min_length=1, max_length=100)
    display_name: str = Field(min_length=1, max_length=100)
    password: SecretStr = Field(min_length=15, max_length=128)


class Spa(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        path = path.replace(os.sep, "/")
        if path in {"", "."}:
            path = "index.html"
        if any(part.startswith(".") for part in path.split("/")):
            raise HTTPException(404)
        try:
            response = await super().get_response(path, scope)
        except HTTPException as error:
            root = path.split("/", 1)[0]
            if (
                error.status_code != 404
                or root
                not in {
                    "",
                    "login",
                    "setup",
                    "account",
                    "password",
                    "users",
                    "sessions",
                    "tokens",
                    "audit",
                    "data-types",
                    "data",
                    "publications",
                    "claims",
                    "devices",
                    "device-tasks",
                }
                or "." in path
            ):
                raise
            response = await super().get_response("index.html", scope)
        response.headers["Cache-Control"] = (
            "no-cache"
            if path.endswith(".html") or "." not in path
            else "public, max-age=31536000, immutable"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


class Boundary:
    def __init__(self, app: ASGIApp, public: dict[str, Any]) -> None:
        self.app, self.public = app, public
        self.networks = [ipaddress.ip_network(value) for value in public.get("proxies", [])]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        original_send = send

        async def secured_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                response_headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() != b"x-content-type-options"
                    and (not path.startswith("/api/") or key.lower() != b"cache-control")
                ]
                response_headers.append((b"x-content-type-options", b"nosniff"))
                if path.startswith("/api/"):
                    response_headers.append((b"cache-control", b"no-store"))
                message = dict(message, headers=response_headers)
            await original_send(message)

        send = secured_send
        if path == "/healthz":
            return await self.app(scope, receive, send)
        pairs = scope["headers"]
        headers = {key.lower(): value for key, value in pairs}
        try:
            peer = ipaddress.ip_address(scope.get("client", ("0.0.0.0", 0))[0])
        except (ValueError, TypeError):
            return await failure(400, "REQUEST_REJECTED")(scope, receive, send)
        if self.public.get("policy") == "request_host":
            try:
                verified = verified_origin(pairs)
            except ValueError:
                return await failure(403, "ORIGIN_REJECTED")(scope, receive, send)
            forwarded_names = {
                b"forwarded",
                b"x-forwarded-for",
                b"x-real-ip",
                b"x-forwarded-host",
                b"x-forwarded-proto",
            }
            scope = dict(
                scope, headers=[(k, v) for k, v in pairs if k.lower() not in forwarded_names]
            )
            scope["api_platform.request_host"] = True
            if verified is not None:
                scope["api_platform.verified_origin"] = verified
            if path == "/api/v1/setup/administrator" and verified is None:
                return await failure(403, "ORIGIN_REJECTED")(scope, receive, send)
        else:
            origin = urlsplit(self.public["origin"])
            if (
                not any(peer in network for network in self.networks)
                or sum(k.lower() == b"host" for k, _ in pairs) != 1
                or headers.get(b"host", b"").decode("latin1") != origin.netloc
                or sum(k.lower() == b"x-forwarded-proto" for k, _ in pairs) != 1
                or headers.get(b"x-forwarded-proto") != b"https"
                or (
                    path == "/api/v1/setup/administrator"
                    and headers.get(b"origin", b"").decode("latin1") != self.public["origin"]
                )
                or sum(k.lower() == b"origin" for k, _ in pairs) > 1
                or sum(k.lower() == b"x-forwarded-for" for k, _ in pairs) > 1
                or (
                    b"origin" in headers
                    and headers[b"origin"].decode("latin1") != self.public["origin"]
                )
            ):
                return await failure(403, "ORIGIN_REJECTED")(scope, receive, send)
            scope = dict(scope, scheme="https", server=(origin.hostname, origin.port or 443))
            forwarded = headers.get(b"x-forwarded-for", b"").decode("latin1")
            if forwarded:
                try:
                    addresses = [
                        ipaddress.ip_address(item.strip()) for item in forwarded.split(",")
                    ]
                    require(len(addresses) <= 16)
                    for address in reversed(addresses):
                        peer = address
                        if not any(address in network for network in self.networks):
                            break
                    scope["client"] = (str(peer), 0)
                except ValueError:
                    return await failure(400, "REQUEST_REJECTED")(scope, receive, send)
        limit, code = 1048576, "REQUEST_TOO_LARGE"
        if path.startswith(("/api/v1/data-types", "/api/v1/data-records")):
            limit, code = 65536, "PAYLOAD_TOO_LARGE"
        elif path.startswith(
            (
                "/api/v1/setup",
                "/api/v1/devices",
                "/api/v1/device-",
                "/api/v1/data-publications",
                "/api/v1/data-claims",
            )
        ):
            limit = 16384
        body = bytearray()
        try:
            async with asyncio.timeout(30):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    body.extend(message.get("body", b""))
                    if len(body) > limit:
                        return await failure(413, code)(scope, receive, send)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            return await failure(408, "REQUEST_REJECTED")(scope, receive, send)
        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)


def create_app(
    directory: Path = Path("/run/control"),
    static: Path = Path("/app/frontend"),
) -> Boundary:
    _, public = load(control_root=directory)
    app = business_app()
    original = app.router.lifespan_context
    original_validation = app.exception_handlers[RequestValidationError]

    @app.exception_handler(RequestValidationError)
    async def setup_validation(request: Request, error: RequestValidationError) -> Response:
        if request.url.path.startswith("/api/v1/setup/"):
            return failure(422, "SETUP_INVALID_INPUT")
        response = original_validation(request, error)
        if inspect.isawaitable(response):
            response = await response
        if not isinstance(response, Response):
            raise RuntimeError("Invalid validation response")
        return response

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        async with original(application):
            application.state.setup = SetupService(application.state.resources, directory)
            # Reconcile a commit that completed before a prior process lost its response.
            await application.state.setup.status()
            yield

    app.router.lifespan_context = lifespan

    @app.get("/healthz")
    async def health(request: Request) -> JSONResponse:
        try:
            await request.app.state.setup.dependency_ready()
            return success({"status": "ready"})
        except Exception:
            return failure(503, "DEPLOYMENT_UNAVAILABLE")

    @app.middleware("http")
    async def gate(request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.url.path.startswith("/api/") and not request.url.path.startswith(
            "/api/v1/setup/"
        ):
            try:
                state = json.loads(await asyncio.to_thread(read, directory / "state.json", 10001))
                if state != {"phase": "READY", "consumed": True}:
                    return failure(503, "SETUP_REQUIRED")
            except Exception:
                return failure(503, "DEPLOYMENT_UNAVAILABLE")
        return await call_next(request)

    @app.get("/api/v1/setup/status")
    async def setup_status(request: Request) -> JSONResponse:
        try:
            data: dict[str, object] = {"state": await request.app.state.setup.status()}
            if public.get("policy") == "request_host":
                data["authentication"] = dict(
                    policy="origin_scheme_v1",
                    https_transport="cookie",
                    http_transport="shared",
                    installation_id=public["installation_id"],
                )
            return success(data)
        except Exception:
            return failure(503, "DEPLOYMENT_UNAVAILABLE")

    @app.post("/api/v1/setup/administrator")
    async def setup_administrator(request: Request, values: SetupRequest) -> JSONResponse:
        if (
            request.headers.get("origin")
            != (
                request.scope.get("api_platform.verified_origin")
                if public.get("policy") == "request_host"
                else public["origin"]
            )
            or request.headers.get("content-type", "").split(";")[0] != "application/json"
        ):
            return failure(403, "ORIGIN_REJECTED")
        try:
            await request.app.state.setup.create(
                values.setup_code.get_secret_value(),
                values.username,
                values.display_name,
                values.password.get_secret_value(),
            )
            return success({"state": "complete"})
        except SetupFailure as error:
            return failure(error.status, error.code)
        except Exception:
            return failure(503, "DEPLOYMENT_UNAVAILABLE")

    # The business app registers its generic /{route}/{method} dispatcher last; the endpoints
    # above must be matched before it, otherwise it answers them with 404.
    own = {"/healthz", "/api/v1/setup/status", "/api/v1/setup/administrator"}
    mine = [item for item in app.router.routes if getattr(item, "path", None) in own]
    app.router.routes[:] = mine + [item for item in app.router.routes if item not in mine]
    app.mount("/", Spa(directory=str(static), html=True, check_dir=True))
    return Boundary(app, public)
