"""Authenticate and rate-limit before opening heartbeat identity locks."""

from datetime import datetime
from uuid import UUID

from api_platform.application.device_presence import (
    HeartbeatActor,
    PresenceSnapshot,
    heartbeat,
    snapshot,
)
from api_platform.application.identity_tokens import ActorReference, IdentityForbidden
from api_platform.bootstrap.auth_operations import ComposedAuthOperations, _available
from api_platform.bootstrap.resources import Resources
from api_platform.bootstrap.settings import Settings
from api_platform.infrastructure.device_presence import SqlPresenceWork
from api_platform.infrastructure.token_security import CredentialTokenSecurity


class ComposedPresenceOperations:
    def __init__(
        self, resources: Resources, auth: ComposedAuthOperations, settings: Settings
    ) -> None:
        self._resources, self._auth = resources, auth
        self.heartbeat_interval_seconds = settings.device_heartbeat_interval_seconds
        self.offline_after_seconds = settings.device_offline_after_seconds
        self._security = CredentialTokenSecurity()

    def _work(self) -> SqlPresenceWork:
        return SqlPresenceWork(self._resources.sessions)

    async def machine(self, value: str) -> HeartbeatActor:
        if not value.startswith("apt1."):
            raise IdentityForbidden()
        identity = await self._auth._machine(value)
        if "device.heartbeat" not in identity.permissions:
            raise IdentityForbidden()
        return HeartbeatActor(identity.user_id, self._security.parse(value))

    async def human(self, value: str) -> ActorReference:
        if value.startswith("apt1."):
            raise IdentityForbidden()
        return await self._auth.actor(value)

    async def heartbeat(self, actor: HeartbeatActor) -> datetime:
        return await _available(heartbeat(self._work, self._security, actor))

    async def snapshot(self, actor: ActorReference, identifiers: list[UUID]) -> PresenceSnapshot:
        return await _available(
            snapshot(self._work, actor, identifiers, self.offline_after_seconds)
        )
