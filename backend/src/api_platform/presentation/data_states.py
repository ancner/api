"""Record status, per-model rules, model access keys and anonymous public access (ADR-042)."""

from typing import Literal, Protocol, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field, JsonValue, ValidationError
from starlette.responses import JSONResponse

from api_platform.application.data_access import IssuedKey, PublicClaim
from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_records import RecordMetadata
from api_platform.application.data_states import (
    Access,
    MethodAccess,
    Order,
    Status,
    StatusChange,
    TypeSettings,
    effective_access,
)
from api_platform.application.data_types import DataActor
from api_platform.application.identity_tokens import TokenMetadata
from api_platform.domain.data_routes import settable_methods
from api_platform.domain.data_rules import Json
from api_platform.presentation.auth import EmptyBody, ProtocolFailure, bearer, body, success
from api_platform.presentation.client import client_ip
from api_platform.presentation.data_types import request_body
from api_platform.presentation.identity import identifier, json_source, metadata

types_router = APIRouter(prefix="/api/v1/data-types")
records_router = APIRouter(prefix="/api/v1/data-records")
public_router = APIRouter(prefix="/api/v1/public/data")


class StateOperations(Protocol):
    async def actor(self, bearer: str) -> DataActor: ...
    async def get_settings(self, actor: DataActor, type_id: UUID) -> TypeSettings: ...
    async def update_settings(
        self, actor: DataActor, type_id: UUID, changes: dict[str, object], request_id: str
    ) -> TypeSettings: ...
    async def set_status(
        self, actor: DataActor, record_id: UUID, target: Status, request_id: str
    ) -> StatusChange: ...
    async def keys(self, actor: DataActor, type_id: UUID) -> list[TokenMetadata]: ...
    async def issue_key(
        self,
        actor: DataActor,
        type_id: UUID,
        name: str,
        scopes: frozenset[str],
        days: int | None,
        request_id: str,
    ) -> IssuedKey: ...
    async def revoke_key(
        self, actor: DataActor, type_id: UUID, token_id: UUID, request_id: str
    ) -> None: ...
    async def delete_key(
        self, actor: DataActor, type_id: UUID, token_id: UUID, request_id: str
    ) -> None: ...
    async def reveal_key(
        self, actor: DataActor, type_id: UUID, token_id: UUID, request_id: str
    ) -> str: ...
    async def public_submit(
        self,
        code: str,
        payload: dict[str, Json],
        submission_id: UUID | None,
        address: str,
        request_id: str,
    ) -> RecordMetadata: ...
    async def public_claim(
        self,
        code: str,
        order: Order | None,
        claim_request_id: UUID | None,
        address: str,
        request_id: str,
    ) -> PublicClaim: ...
    async def public_report(
        self,
        code: str,
        claim_id: UUID,
        result: Literal["succeeded", "released"],
        address: str,
        request_id: str,
    ) -> StatusChange: ...


def operations(request: Request) -> StateOperations:
    value = getattr(request.app.state, "data_states", None)
    if value is None:
        raise DataUnavailableError()
    return cast(StateOperations, value)


def settings_summary(value: TypeSettings) -> dict[str, object]:
    return {
        "type_id": str(value.type_id),
        "allow_repeat_claim": value.allow_repeat_claim,
        "default_order": value.default_order,
        "submit_access": value.submit_access,
        "claim_access": value.claim_access,
        "effective_submit_access": value.effective_submit,
        "effective_claim_access": value.effective_claim,
        "method_access": value.method_access,
        "open_fields": value.open_fields,
        "rate_rules": value.rate_rules,
        # What each non-manager method of the route resolves to for this model right now.
        "effective_access": {
            name: effective_access(value, name)
            for name in value.route_methods
            if name in settable_methods()
        },
        "public_rate_limit": value.public_rate_limit,
        "updated_at": value.updated_at.isoformat() if value.updated_at else None,
    }


class RateRuleBody(EmptyBody):
    by: list[str] = Field(min_length=1, max_length=3)
    window: int = Field(ge=1, le=86400)
    limit: int = Field(ge=1, le=100000)
    methods: list[str] = Field(default_factory=list, max_length=40)
    scope: Literal["guests", "all"] = "guests"


class SettingsBody(EmptyBody):
    allow_repeat_claim: bool | None = None
    default_order: Order | None = None
    submit_access: Access | None = None
    claim_access: Access | None = None
    method_access: dict[str, MethodAccess] | None = None
    open_fields: list[str] | None = Field(default=None, max_length=4)
    rate_rules: list[RateRuleBody] | None = Field(default=None, max_length=8)
    public_rate_limit: int | None = Field(default=None, ge=1, le=100000)


@types_router.get("/{type_id}/settings")
async def get_settings(type_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    return success(settings_summary(await service.get_settings(actor, identifier(type_id))))


@types_router.put("/{type_id}/settings")
async def put_settings(type_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    json_source(request)
    parsed = cast(SettingsBody, await body(request, SettingsBody))
    # Only fields that were actually sent change; an explicit null clears the rate limit.
    changes = {
        name: [item.model_dump() if isinstance(item, RateRuleBody) else item for item in value]
        if isinstance(value := getattr(parsed, name), list)
        else value
        for name in parsed.model_fields_set
    }
    value = await service.update_settings(
        actor, identifier(type_id), changes, request.state.request_id
    )
    return success(settings_summary(value))


# ------------------------------------------------------------------ access keys
class KeyBody(EmptyBody):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(min_length=1, max_length=8)
    # null = never expires
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


@types_router.get("/{type_id}/access-keys")
async def list_keys(type_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    items = await service.keys(actor, identifier(type_id))
    return success({"items": [metadata(item) for item in items], "total": len(items)})


@types_router.post("/{type_id}/access-keys")
async def issue_key(type_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    json_source(request)
    parsed = cast(KeyBody, await body(request, KeyBody))
    if not parsed.name.strip() or len(set(parsed.scopes)) != len(parsed.scopes):
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    issued = await service.issue_key(
        actor,
        identifier(type_id),
        parsed.name,
        frozenset(parsed.scopes),
        parsed.expires_in_days,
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


@types_router.post("/{type_id}/access-keys/{token_id}/revoke")
async def revoke_key(type_id: str, token_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.revoke_key(
        actor, identifier(type_id), identifier(token_id), request.state.request_id
    )
    return success({})


@types_router.delete("/{type_id}/access-keys/{token_id}")
async def delete_key(type_id: str, token_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    await service.delete_key(
        actor, identifier(type_id), identifier(token_id), request.state.request_id
    )
    return success({})


@types_router.get("/{type_id}/access-keys/{token_id}/secret")
async def reveal_key(type_id: str, token_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    value = await service.reveal_key(
        actor, identifier(type_id), identifier(token_id), request.state.request_id
    )
    return JSONResponse(
        {"code": 200, "message": "success", "data": {"token": value}},
        headers={"Cache-Control": "no-store"},
    )


# ------------------------------------------------------------------ record status
class StatusBody(EmptyBody):
    status: Status


def status_summary(change: StatusChange) -> dict[str, object]:
    return {
        "record_id": str(change.record_id),
        "type_id": str(change.type_id),
        "previous": change.previous,
        "status": change.current,
    }


@records_router.put("/{record_id}/status")
async def put_status(record_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    actor = await service.actor(bearer(request))
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    json_source(request)
    parsed = cast(StatusBody, await body(request, StatusBody))
    change = await service.set_status(
        actor, identifier(record_id), parsed.status, request.state.request_id
    )
    return success(status_summary(change))


# ------------------------------------------------------------------ anonymous access
class PublicSubmit(EmptyBody):
    payload: dict[str, JsonValue] = Field(repr=False)
    submission_id: str | None = Field(default=None, min_length=36, max_length=36)


class PublicClaimBody(EmptyBody):
    order: Order | None = None
    request_id: str | None = Field(default=None, min_length=36, max_length=36)


class PublicResultBody(EmptyBody):
    result: Literal["succeeded", "released"]


def address(request: Request) -> str:
    return client_ip(request, "unknown")


def optional_id(value: str | None) -> UUID | None:
    if value is None:
        return None
    parsed = identifier(value)
    if parsed.version != 4:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    return parsed


def code_of(value: str) -> str:
    if not 3 <= len(value) <= 64 or not value.isascii():
        raise ProtocolFailure(404, "RESOURCE_NOT_FOUND")
    return value


@public_router.post("/{code}/records")
async def public_submit(code: str, request: Request) -> JSONResponse:
    service = operations(request)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    try:
        parsed = PublicSubmit.model_validate(await request_body(request))
    except ValidationError:
        raise ProtocolFailure(422, "VALIDATION_FAILED") from None
    saved = await service.public_submit(
        code_of(code),
        parsed.payload,
        optional_id(parsed.submission_id),
        address(request),
        request.state.request_id,
    )
    return JSONResponse(
        {
            "code": 201,
            "message": "success",
            "data": {
                "id": str(saved.id),
                "submission_id": str(saved.submission_id),
                "created_at": saved.created_at.isoformat(),
            },
        },
        status_code=201,
    )


@public_router.post("/{code}/claims")
async def public_claim(code: str, request: Request) -> JSONResponse:
    service = operations(request)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    json_source(request)
    parsed = cast(PublicClaimBody, await body(request, PublicClaimBody))
    result = await service.public_claim(
        code_of(code),
        parsed.order,
        optional_id(parsed.request_id),
        address(request),
        request.state.request_id,
    )
    claim = result.claim
    return JSONResponse(
        {
            "code": 200,
            "message": "success",
            "data": {
                "claim_id": str(claim.id),
                "request_id": str(claim.request_id),
                "outcome": claim.outcome,
                "payload": result.payload,
                "created_at": claim.created_at.isoformat(),
            },
        },
        headers={"Cache-Control": "no-store"},
    )


@public_router.post("/{code}/claims/{claim_id}/result")
async def public_result(code: str, claim_id: str, request: Request) -> JSONResponse:
    service = operations(request)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    json_source(request)
    parsed = cast(PublicResultBody, await body(request, PublicResultBody))
    change = await service.public_report(
        code_of(code),
        identifier(claim_id),
        parsed.result,
        address(request),
        request.state.request_id,
    )
    return success(status_summary(change))
