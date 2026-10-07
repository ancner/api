"""User protocol adapter; role grants and target visibility remain application rules."""

from typing import cast

from fastapi import APIRouter, Request
from pydantic import Field
from starlette.responses import JSONResponse

from api_platform.application.identity_http import IdentityOperations
from api_platform.application.identity_users import UserMetadata
from api_platform.presentation.auth import EmptyBody, bearer, body, operations, success
from api_platform.presentation.identity import identifier, json_source, pagination

router = APIRouter(prefix="/api/v1")


class UserBody(EmptyBody):
    username: str = Field(min_length=3, max_length=64)
    display_name: str = Field(min_length=1, max_length=100)
    role_code: str = Field(min_length=1, max_length=32)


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
