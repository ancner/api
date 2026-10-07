"""Compose application use cases and translate infrastructure failures at their boundary."""

from collections.abc import Awaitable
from typing import TypeVar

import jwt
from sqlalchemy.exc import SQLAlchemyError

from api_platform.application.identity_login import PreloginContext, create_prelogin_context, login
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
from api_platform.bootstrap.resources import Resources
from api_platform.infrastructure.access_tokens import InvalidAccessToken
from api_platform.infrastructure.login_limiter import RedisLoginLimiter
from api_platform.infrastructure.passwords import PasswordCapacityError
from api_platform.infrastructure.prelogin import RedisPreloginStore
from api_platform.infrastructure.refresh_limiter import RedisRefreshLimiter
from api_platform.infrastructure.session_security import CredentialSessionSecurity

T = TypeVar("T")


async def _available(operation: Awaitable[T]) -> T:
    try:
        return await operation
    except PasswordCapacityError:
        raise AuthenticationServiceBusy from None
    except (SQLAlchemyError, jwt.PyJWTError, TimeoutError, OSError):
        raise AuthenticationLimiterUnavailable from None


class ComposedAuthOperations:
    def __init__(self, resources: Resources) -> None:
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
