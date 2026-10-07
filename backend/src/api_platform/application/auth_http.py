"""Transport-facing operations port. No framework or storage dependency."""

from typing import Protocol

from api_platform.application.identity_login import PreloginContext
from api_platform.application.identity_sessions import SessionTokens, SessionUser


class AuthOperations(Protocol):
    allowed_origins: tuple[str, ...]
    development_cookie_insecure: bool

    async def context(self, refresh: str | None, origin: str) -> PreloginContext: ...
    async def preflight(
        self, kind: str, credential: str, csrf: str, origin: str, peer: str
    ) -> None: ...
    async def login(
        self,
        username: str,
        password: str,
        credential: str,
        csrf: str,
        origin: str,
        peer: str,
    ) -> tuple[SessionTokens, str]: ...
    async def refresh(
        self, credential: str, csrf: str, origin: str, peer: str, *, ip_limit_checked: bool = False
    ) -> SessionTokens: ...
    async def logout(self, credential: str, csrf: str, origin: str) -> None: ...
    async def authenticate(self, access_token: str) -> SessionUser: ...
