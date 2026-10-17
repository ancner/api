"""Compose device use cases and existing authenticated human references."""

from uuid import UUID

from api_platform.application.devices import (
    Device,
    catalogue,
    change_device,
    create_device,
    detail,
    preflight,
)
from api_platform.application.identity_tokens import ActorReference
from api_platform.bootstrap.auth_operations import ComposedAuthOperations, _available
from api_platform.bootstrap.resources import Resources
from api_platform.infrastructure.devices import SqlDeviceWork


class ComposedDeviceOperations:
    def __init__(self, resources: Resources, auth: ComposedAuthOperations) -> None:
        self._resources, self._auth = resources, auth

    def _work(self) -> SqlDeviceWork:
        return SqlDeviceWork(self._resources.sessions)

    async def actor(self, value: str) -> ActorReference:
        return await self._auth.actor(value)

    async def preflight(self, actor: ActorReference, *, write: bool) -> None:
        await _available(preflight(self._work, actor, write=write))

    async def page(
        self, actor: ActorReference, page: int, size: int, code: str | None, status: str | None
    ) -> tuple[list[Device], int]:
        return await _available(catalogue(self._work, actor, page, size, code, status))

    async def get(self, actor: ActorReference, target: UUID) -> Device:
        return await _available(detail(self._work, actor, target))

    async def create(self, actor: ActorReference, code: str, name: str, request_id: str) -> Device:
        return await _available(create_device(self._work, actor, code, name, request_id))

    async def change(
        self,
        actor: ActorReference,
        target: UUID,
        expected: int,
        value: str,
        *,
        status: bool,
        request_id: str,
    ) -> Device:
        return await _available(
            change_device(
                self._work, actor, target, expected, value, status=status, request_id=request_id
            )
        )
