"""Identity transport operations and safe profile summaries."""

from typing import Protocol
from uuid import UUID

from api_platform.application.auth_http import AuthOperations
from api_platform.application.identity_management import AuditMetadata
from api_platform.application.identity_self_service import SessionMetadata
from api_platform.application.identity_tokens import ActorReference, IssuedToken, TokenMetadata
from api_platform.application.identity_users import CreatedUser, UserMetadata
from api_platform.domain.claim_rules import CLAIM_ACTIONS
from api_platform.domain.task_rules import TASK_ACTIONS, TASK_MACHINE_ACTIONS


class IdentityOperations(AuthOperations, Protocol):
    async def management_preflight(self, actor: ActorReference, target: UUID | None) -> None: ...
    async def management_sessions(
        self, actor: ActorReference, target: UUID, page: int, size: int
    ) -> tuple[list[SessionMetadata], int]: ...
    async def security_audit(
        self, actor: ActorReference, page: int, size: int
    ) -> tuple[list[AuditMetadata], int]: ...
    async def revoke_managed_session(
        self,
        actor: ActorReference,
        target: UUID,
        session_id: UUID,
        credential: str | None,
        csrf: str,
        origin: str,
        request_id: str,
    ) -> None: ...
    async def mutation_preflight(
        self, actor: ActorReference, target: UUID, action: str
    ) -> None: ...
    async def mutate_user(
        self, actor: ActorReference, target: UUID, action: str, value: str | None, request_id: str
    ) -> CreatedUser: ...
    async def create_user_preflight(self, actor: ActorReference) -> None: ...
    async def roles(self, actor: ActorReference) -> list[dict[str, object]]: ...
    async def users(
        self, actor: ActorReference, page: int, size: int
    ) -> tuple[list[UserMetadata], int]: ...
    async def user(self, actor: ActorReference, target: UUID) -> UserMetadata: ...
    async def create_user(
        self,
        actor: ActorReference,
        username: str,
        display_name: str,
        role_code: str,
        request_id: str,
    ) -> CreatedUser: ...
    async def password_preflight(
        self, actor: ActorReference, credential: str, csrf: str, origin: str, peer: str
    ) -> None: ...
    async def change_password(
        self,
        actor: ActorReference,
        credential: str,
        csrf: str,
        origin: str,
        peer: str,
        current: str,
        new: str,
    ) -> None: ...
    async def sessions(
        self, actor: ActorReference, page: int, size: int
    ) -> tuple[list[SessionMetadata], int]: ...
    async def revoke_session(
        self, actor: ActorReference, target: UUID, credential: str | None, csrf: str, origin: str
    ) -> None: ...
    async def actor(self, value: str) -> ActorReference: ...
    async def profile(self, value: str) -> dict[str, object]: ...
    async def reauth_preflight(
        self, actor: ActorReference, credential: str, csrf: str, origin: str, peer: str
    ) -> None: ...
    async def reauth(
        self,
        actor: ActorReference,
        credential: str,
        csrf: str,
        origin: str,
        peer: str,
        password: str,
    ) -> None: ...
    async def tokens(
        self, actor: ActorReference, target: UUID, page: int, size: int
    ) -> tuple[list[TokenMetadata], int]: ...
    async def issue(
        self,
        actor: ActorReference,
        target: UUID,
        name: str,
        scopes: frozenset[str],
        days: int,
        request_id: str,
    ) -> IssuedToken: ...
    async def revoke(
        self, actor: ActorReference, target: UUID, token: UUID, request_id: str
    ) -> None: ...
    async def reveal(
        self, actor: ActorReference, target: UUID, token: UUID, request_id: str
    ) -> str: ...


def profile_summary(
    user_id: UUID,
    principal: str,
    role: str,
    permissions: frozenset[str],
    *,
    machine: bool,
    temporary: bool = False,
    claims_enabled: bool = False,
    publications_enabled: bool = False,
    devices_enabled: bool = False,
    presence_enabled: bool = False,
    tasks_enabled: bool = False,
    device_managed: bool = False,
) -> dict[str, object]:
    if not tasks_enabled or not devices_enabled:
        permissions -= TASK_ACTIONS
    elif machine:
        permissions -= TASK_ACTIONS - TASK_MACHINE_ACTIONS
        if not device_managed or role != "api_user":
            permissions -= TASK_ACTIONS
    elif role != "super_admin":
        permissions -= TASK_ACTIONS
    if not presence_enabled or not devices_enabled:
        permissions -= frozenset({"device.presence.read", "device.heartbeat"})
    else:
        if machine or role != "super_admin":
            permissions -= frozenset({"device.presence.read"})
        if (machine and (not device_managed or role != "api_user")) or (
            not machine and role != "super_admin"
        ):
            permissions -= frozenset({"device.heartbeat"})
    if not devices_enabled or machine or role != "super_admin":
        permissions -= frozenset({"device.read", "device.manage"})
    if not claims_enabled:
        permissions -= CLAIM_ACTIONS - (
            frozenset({"data.publish.manage"}) if publications_enabled else frozenset()
        )
    if machine or role != "super_admin":
        permissions -= frozenset({"data.publish.manage"})
    if temporary:
        permissions &= frozenset({"profile.read", "profile.password.change", "session.revoke"})
    ranges: dict[str, list[str]] = {}
    for action in sorted(permissions):
        scope = ["self"]
        if action in TASK_ACTIONS and not machine:
            scope = ["machine"] if action in {"task.pull", "task.execute"} else ["all"]
        if action == "device.heartbeat" and not machine:
            scope = ["machine"]
        if action == "data.type.read":
            scope = ["all"]
        if not machine and not temporary:
            if action in {"token.read", "token.issue"} and role in {"admin", "super_admin"}:
                scope = ["self", "machine"]
            elif (
                action
                in {
                    "data.type.manage",
                    "data.publish.manage",
                    "device.read",
                    "device.manage",
                    "device.presence.read",
                }
                and role == "super_admin"
            ):
                scope = ["all"]
            elif (action == "data.read" and role in {"admin", "super_admin"}) or (
                action == "data.payload.read" and role == "super_admin"
            ):
                scope = ["all"]
            elif action.startswith("user.") or action in {
                "token.revoke",
                "session.read",
                "session.revoke",
                "audit.read",
            }:
                scope = (
                    ["all"]
                    if role == "super_admin"
                    else (["self", "non_privileged"] if role == "admin" else ["self"])
                )
                if role == "admin" and action in {
                    "user.create",
                    "user.status.update",
                    "user.role.update",
                    "user.password.reset",
                }:
                    scope = ["non_privileged"]
        ranges[action] = scope
    return {
        "id": str(user_id),
        "principal_type": principal,
        "role": role,
        "actions": sorted(permissions),
        "ranges": ranges,
        "must_change_password": temporary,
    }
