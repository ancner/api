"""User protocol adapter; role grants and target visibility remain application rules."""

from typing import Literal, cast

from fastapi import APIRouter, Request
from pydantic import Field
from starlette.responses import JSONResponse

from api_platform.application.identity_http import IdentityOperations
from api_platform.application.identity_users import CreatedUser, UserMetadata
from api_platform.presentation.auth import EmptyBody, bearer, body, operations, success
from api_platform.presentation.identity import identifier, json_source, pagination

router = APIRouter(prefix="/api/v1")


class UserBody(EmptyBody):
    username: str = Field(min_length=3, max_length=64)
    display_name: str = Field(min_length=1, max_length=100)
    role_code: str = Field(min_length=1, max_length=32)


class StatusBody(EmptyBody):
    status: Literal["active", "disabled"]


class RoleBody(EmptyBody):
    role_code: Literal["super_admin", "admin", "user", "api_user"]


def changed(result: CreatedUser) -> dict[str, object]:
    data = metadata(result.metadata)
    if result.temporary_password is not None:
        data.update(
            temporary_password=result.temporary_password,
            password_expires_at=result.password_expires_at.isoformat()
            if result.password_expires_at
            else None,
        )
    return data


@router.put("/users/{user_id}/status")
async def update_status(request: Request, user_id: str) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    target = identifier(user_id)
    await service.mutation_preflight(actor, target, "user.status.update")
    json_source(request)
    payload = await body(request, StatusBody)
    assert isinstance(payload, StatusBody)
    return success(
        changed(
            await service.mutate_user(
                actor, target, "user.status.update", payload.status, request.state.request_id
            )
        )
    )


@router.put("/users/{user_id}/role")
async def update_role(request: Request, user_id: str) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    target = identifier(user_id)
    await service.mutation_preflight(actor, target, "user.role.update")
    json_source(request)
    payload = await body(request, RoleBody)
    assert isinstance(payload, RoleBody)
    return success(
        changed(
            await service.mutate_user(
                actor, target, "user.role.update", payload.role_code, request.state.request_id
            )
        )
    )


@router.post("/users/{user_id}/password-reset")
async def reset_password(request: Request, user_id: str) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    target = identifier(user_id)
    await service.mutation_preflight(actor, target, "user.password.reset")
    json_source(request)
    await body(request, EmptyBody)
    return success(
        changed(
            await service.mutate_user(
                actor, target, "user.password.reset", None, request.state.request_id
            )
        )
    )


def metadata(user: UserMetadata) -> dict[str, object]:
    return {
        "id": str(user.id),
        "username": user.username,
        "display_name": user.display_name,
        "principal_type": user.principal_type,
        "role_code": user.role_code,
        "status": user.status,
        "must_change_password": user.must_change_password,
        "created_at": user.created_at.isoformat(),
        "updated_at": user.updated_at.isoformat(),
        "device_managed": user.device_managed,
    }


@router.get("/roles")
async def roles(request: Request) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    return success({"items": await service.roles(actor)})


@router.get("/users")
async def users(request: Request) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    page, size = pagination(request)
    items, total = await service.users(actor, page, size)
    return success(
        {
            "items": [metadata(user) for user in items],
            "total": total,
            "page": page,
            "page_size": size,
        }
    )


@router.get("/users/{user_id}")
async def user(request: Request, user_id: str) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    return success(metadata(await service.user(actor, identifier(user_id))))


@router.post("/users")
async def create_user(request: Request) -> JSONResponse:
    service = cast(IdentityOperations, operations(request))
    actor = await service.actor(bearer(request))
    await service.create_user_preflight(actor)
    json_source(request)
    payload = await body(request, UserBody)
    assert isinstance(payload, UserBody)
    result = await service.create_user(
        actor, payload.username, payload.display_name, payload.role_code, request.state.request_id
    )
    data = metadata(result.metadata)
    if result.temporary_password is not None:
        data.update(
            temporary_password=result.temporary_password,
            password_expires_at=result.password_expires_at.isoformat()
            if result.password_expires_at
            else None,
        )
    return JSONResponse(
        {"code": 201, "message": "success", "data": data},
        status_code=201,
        headers={"Cache-Control": "no-store"},
    )
