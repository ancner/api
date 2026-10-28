"""Compose application use cases and translate infrastructure failures at their boundary."""

from collections.abc import Awaitable
from copy import copy
from typing import TypeVar
from uuid import UUID

import jwt
from sqlalchemy.exc import SQLAlchemyError

from api_platform.application.identity_http import profile_summary
from api_platform.application.identity_login import PreloginContext, create_prelogin_context, login
from api_platform.application.identity_management import (
    AuditMetadata,
    management_preflight,
    management_sessions,
    revoke_managed_session,
    security_audit,
)
from api_platform.application.identity_reauthentication import (
    reauthenticate,
    reauthentication_preflight,
)
from api_platform.application.identity_self_service import (
    SessionMetadata,
    change_password,
    own_sessions,
    password_preflight,
    revoke_own_session,
)
from api_platform.application.identity_sessions import (
    AuthenticationFailed,
    AuthenticationLimiterUnavailable,
    AuthenticationServiceBusy,
    SessionTokens,
    SessionUser,
    check_session_csrf,
    current_session_context,
    logout_session,
    refresh_session,
    validate_access_session,
)
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    IssuedToken,
    TokenIdentity,
    TokenMetadata,
    authenticate_token,
    current_user,
    issue_token,
    list_tokens,
    require_token_permission,
    reveal_token,
    revoke_token,
)
from api_platform.application.identity_users import (
    CreatedUser,
    UserMetadata,
    create_user,
    creation_preflight,
    mutate_user,
    mutation_preflight,
    visible_roles,
    visible_user,
    visible_users,
)
from api_platform.bootstrap.resources import Resources
from api_platform.infrastructure.access_tokens import InvalidAccessToken
from api_platform.infrastructure.login_limiter import RedisLoginLimiter
from api_platform.infrastructure.passwords import PasswordCapacityError
from api_platform.infrastructure.prelogin import RedisPreloginStore
from api_platform.infrastructure.refresh_limiter import RedisRefreshLimiter
from api_platform.infrastructure.session_security import CredentialSessionSecurity
from api_platform.infrastructure.token_limiter import RedisTokenLimiter
from api_platform.infrastructure.token_security import CredentialTokenSecurity
from api_platform.infrastructure.token_vault import AeadTokenVault

T = TypeVar("T")


async def _available(operation: Awaitable[T]) -> T:
    try:
        return await operation
    except PasswordCapacityError:
        raise AuthenticationServiceBusy from None
    except (SQLAlchemyError, jwt.PyJWTError, TimeoutError, OSError):
        raise AuthenticationLimiterUnavailable from None


class ComposedAuthOperations:
    def for_origin(self, origin: str) -> "ComposedAuthOperations":
        """Request-local composition after the appliance validates Host and Origin."""
        scoped = copy(self)
        scoped.allowed_origins = (origin,)
        scoped._security = CredentialSessionSecurity(
            self._identity.access_tokens,
            self._identity.csrf_key.get_secret_value(),
            scoped.allowed_origins,
        )
        return scoped

    def __init__(
        self,
        resources: Resources,
        *,
        publications_enabled: bool = False,
        claims_enabled: bool = False,
        devices_enabled: bool = False,
        presence_enabled: bool = False,
        tasks_enabled: bool = False,
    ) -> None:
        self._publications_enabled = publications_enabled
        self._claims_enabled = claims_enabled
        self._devices_enabled = devices_enabled
        self._presence_enabled = presence_enabled
        self._tasks_enabled = tasks_enabled
        identity = resources.identity
        if identity is None:
            raise AuthenticationLimiterUnavailable
        self.allowed_origins = identity.allowed_origins
        self.development_cookie_insecure = identity.development_cookie_insecure
        self._identity = identity
        self._resources = resources
        self._security = CredentialSessionSecurity(
            identity.access_tokens, identity.csrf_key.get_secret_value(), identity.allowed_origins
        )
        self._prelogin = RedisPreloginStore(resources.redis)
        self._login_limiter = RedisLoginLimiter(resources.redis)
        self._refresh_limiter = RedisRefreshLimiter(resources.redis)
        self._token_security = CredentialTokenSecurity()
        self._token_vault = (
            AeadTokenVault(resources.data.keys) if resources.data is not None else None
        )
        self._token_limiter = RedisTokenLimiter(resources.redis)

    async def _machine(self, value: str) -> TokenIdentity:
        return await _available(
            authenticate_token(
                self._resources.token_work, self._token_security, self._token_limiter, value=value
            )
        )

    async def roles(self, actor: ActorReference) -> list[dict[str, object]]:
        return await _available(visible_roles(self._resources.user_work, actor))

    async def management_sessions(
        self, actor: ActorReference, target: UUID, page: int, size: int
    ) -> tuple[list[SessionMetadata], int]:
        return await _available(
            management_sessions(self._resources.management_work, actor, target, page, size)
        )

    async def management_preflight(self, actor: ActorReference, target: UUID | None) -> None:
        await _available(management_preflight(self._resources.management_work, actor, target))

    async def security_audit(
        self, actor: ActorReference, page: int, size: int
    ) -> tuple[list[AuditMetadata], int]:
        return await _available(security_audit(self._resources.management_work, actor, page, size))

    async def revoke_managed_session(
        self,
        actor: ActorReference,
        target: UUID,
        session_id: UUID,
        credential: str | None,
        csrf: str,
        origin: str,
        request_id: str,
    ) -> None:
        await _available(
            revoke_managed_session(
                self._resources.management_work,
                self._security,
                actor=actor,
                target=target,
                session_id=session_id,
                credential=credential,
                csrf=csrf,
                origin=origin,
                request_id=request_id,
            )
        )

    async def mutation_preflight(self, actor: ActorReference, target: UUID, action: str) -> None:
        await _available(mutation_preflight(self._resources.user_work, actor, target, action))

    async def mutate_user(
        self, actor: ActorReference, target: UUID, action: str, value: str | None, request_id: str
    ) -> CreatedUser:
        return await _available(
            mutate_user(
                self._resources.user_work,
                self._identity.passwords,
                actor=actor,
                target=target,
                action=action,
                value=value,
                request_id=request_id,
            )
        )

    async def create_user_preflight(self, actor: ActorReference) -> None:
        await _available(creation_preflight(self._resources.user_work, actor))

    async def users(
        self, actor: ActorReference, page: int, size: int
    ) -> tuple[list[UserMetadata], int]:
        return await _available(
            visible_users(self._resources.user_work, actor, page=page, size=size)
        )

    async def user(self, actor: ActorReference, target: UUID) -> UserMetadata:
        return await _available(visible_user(self._resources.user_work, actor, target))

    async def create_user(
        self,
        actor: ActorReference,
        username: str,
        display_name: str,
        role_code: str,
        request_id: str,
    ) -> CreatedUser:
        return await _available(
            create_user(
                self._resources.user_work,
                self._identity.passwords,
                actor=actor,
                username=username,
                display_name=display_name,
                role_code=role_code,
                request_id=request_id,
            )
        )

    async def password_preflight(
        self, actor: ActorReference, credential: str, csrf: str, origin: str, peer: str
    ) -> None:
        await _available(
            password_preflight(
                self._resources.self_work,
                self._security,
                self._login_limiter,
                actor=actor,
                credential=credential,
                csrf=csrf,
                origin=origin,
                peer=peer,
            )
        )

    async def change_password(
        self,
        actor: ActorReference,
        credential: str,
        csrf: str,
        origin: str,
        peer: str,
        current: str,
        new: str,
    ) -> None:
        await _available(
            change_password(
                self._resources.self_work,
                self._security,
                self._identity.passwords,
                self._login_limiter,
                actor=actor,
                credential=credential,
                csrf=csrf,
                origin=origin,
                peer=peer,
                current_password=current,
                new_password=new,
                ip_limit_checked=True,
            )
        )

    async def sessions(
        self, actor: ActorReference, page: int, size: int
    ) -> tuple[list[SessionMetadata], int]:
        return await _available(
            own_sessions(self._resources.self_work, actor=actor, page=page, size=size)
        )

    async def revoke_session(
        self, actor: ActorReference, target: UUID, credential: str | None, csrf: str, origin: str
    ) -> None:
        await _available(
            revoke_own_session(
                self._resources.self_work,
                self._security,
                actor=actor,
                target=target,
                credential=credential,
                csrf=csrf,
                origin=origin,
            )
        )

    def _reference(self, value: str) -> ActorReference:
        try:
            identity = self._identity.access_tokens.verify(value)
        except InvalidAccessToken:
            raise AuthenticationFailed from None
        return ActorReference(identity.user_id, identity.session_id)

    async def actor(self, value: str) -> ActorReference:
        if value.startswith("apt1."):
            await self._machine(value)
            raise IdentityForbidden
        reference = self._reference(value)
        await _available(current_user(self._resources.token_work, reference))
        return reference

    async def profile(self, value: str) -> dict[str, object]:
        if value.startswith("apt1."):
            identity = await self._machine(value)
            require_token_permission(identity, "profile.read")
            return profile_summary(
                identity.user_id,
                identity.principal_type,
                identity.role,
                identity.permissions,
                machine=True,
                device_managed=identity.device_managed,
                devices_enabled=self._devices_enabled,
                presence_enabled=self._presence_enabled,
                tasks_enabled=self._tasks_enabled,
                claims_enabled=self._claims_enabled,
            )
        user = await _available(current_user(self._resources.token_work, self._reference(value)))
        return profile_summary(
            user.state.id,
            user.state.principal_type,
            user.role,
            user.permissions,
            machine=False,
            temporary=user.state.must_change_password,
            presence_enabled=self._presence_enabled,
            tasks_enabled=self._tasks_enabled,
            devices_enabled=self._devices_enabled,
            publications_enabled=self._publications_enabled,
            claims_enabled=self._claims_enabled,
        )

    async def reauth_preflight(
        self, actor: ActorReference, credential: str, csrf: str, origin: str, peer: str
    ) -> None:
        await _available(
            reauthentication_preflight(
                self._resources.login_work,
                self._security,
                self._login_limiter,
                actor=actor,
                credential=credential,
                csrf=csrf,
                origin=origin,
                peer=peer,
            )
        )

    async def reauth(
        self,
        actor: ActorReference,
        credential: str,
        csrf: str,
        origin: str,
        peer: str,
        password: str,
    ) -> None:
        await _available(
            reauthenticate(
                self._resources.login_work,
                self._security,
                self._identity.passwords,
                self._login_limiter,
                actor=actor,
                credential=credential,
                csrf=csrf,
                origin=origin,
                peer=peer,
                password=password,
                ip_limit_checked=True,
            )
        )

    async def tokens(
        self, actor: ActorReference, target: UUID, page: int, size: int
    ) -> tuple[list[TokenMetadata], int]:
        return await _available(
            list_tokens(
                self._resources.token_work, actor=actor, target_id=target, page=page, page_size=size
            )
        )

    async def issue(
        self,
        actor: ActorReference,
        target: UUID,
        name: str,
        scopes: frozenset[str],
        days: int,
        request_id: str,
    ) -> IssuedToken:
        return await _available(
            issue_token(
                self._resources.token_work,
                self._token_security,
                actor=actor,
                target_id=target,
                name=name,
                scopes=scopes,
                expires_in_days=days,
                request_id=request_id,
                presence_enabled=self._presence_enabled,
                tasks_enabled=self._tasks_enabled,
                vault=self._token_vault,
            )
        )

    async def reveal(
        self, actor: ActorReference, target: UUID, token: UUID, request_id: str
    ) -> str:
        return await _available(
            reveal_token(
                self._resources.token_work,
                self._token_vault,
                actor=actor,
                target_id=target,
                token_id=token,
                request_id=request_id,
            )
        )

    async def revoke(
        self, actor: ActorReference, target: UUID, token: UUID, request_id: str
    ) -> None:
        await _available(
            revoke_token(
                self._resources.token_work,
                actor=actor,
                target_id=target,
                token_id=token,
                request_id=request_id,
            )
        )

    async def context(self, refresh: str | None, origin: str) -> PreloginContext:
        if refresh is None:
            return await _available(
                create_prelogin_context(self._security, self._prelogin, origin=origin)
            )
        csrf, expires = await _available(
            current_session_context(
                self._resources.session_work, self._security, refresh_token=refresh, origin=origin
            )
        )
        return PreloginContext("", csrf, expires)

    async def preflight(
        self, kind: str, credential: str, csrf: str, origin: str, peer: str
    ) -> None:
        self._security.check_origin(origin)
        if kind == "refresh":
            await _available(self._refresh_limiter.check_ip(peer))
        if kind == "login":
            await _available(self._prelogin.validate(credential, csrf))
        else:
            await _available(
                check_session_csrf(
                    self._resources.session_work,
                    self._security,
                    refresh_token=credential,
                    csrf_token=csrf,
                    origin=origin,
                )
            )

    async def login(
        self,
        username: str,
        password: str,
        credential: str,
        csrf: str,
        origin: str,
        peer: str,
    ) -> tuple[SessionTokens, str]:
        return await _available(
            login(
                self._resources.login_work,
                self._security,
                self._identity.passwords,
                self._prelogin,
                self._login_limiter,
                dummy_hash=self._identity.dummy_password_hash,
                username=username,
                password=password,
                prelogin_token=credential,
                csrf_token=csrf,
                origin=origin,
                client_address=peer,
            )
        )

    async def refresh(
        self, credential: str, csrf: str, origin: str, peer: str, *, ip_limit_checked: bool = False
    ) -> SessionTokens:
        return await _available(
            refresh_session(
                self._resources.session_work,
                self._security,
                self._refresh_limiter,
                refresh_token=credential,
                csrf_token=csrf,
                origin=origin,
                client_address=peer,
                ip_limit_checked=ip_limit_checked,
            )
        )

    async def logout(self, credential: str, csrf: str, origin: str) -> None:
        await _available(
            logout_session(
                self._resources.session_work,
                self._security,
                refresh_token=credential,
                csrf_token=csrf,
                origin=origin,
            )
        )

    async def authenticate(self, access_token: str) -> SessionUser:
        try:
            identity = self._identity.access_tokens.verify(access_token)
        except InvalidAccessToken:
            raise AuthenticationFailed from None
        return await _available(
            validate_access_session(
                self._resources.session_work,
                user_id=identity.user_id,
                session_id=identity.session_id,
            )
        )
