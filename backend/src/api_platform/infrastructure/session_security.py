"""Existing signature/opaque-secret/CSRF primitives adapted to application ports."""

import hmac
from uuid import UUID

from api_platform.application.identity_sessions import (
    AuthenticationCsrfFailed,
    AuthenticationFailed,
    RefreshSecret,
    SessionState,
)
from api_platform.infrastructure.access_tokens import RS256AccessTokens
from api_platform.infrastructure.credentials import (
    InvalidCredential,
    issue_credential,
    parse_credential,
    session_csrf,
)


class CredentialSessionSecurity:
    def __init__(
        self, tokens: RS256AccessTokens, csrf_key: bytes, origins: tuple[str, ...]
    ) -> None:
        self._tokens = tokens
        self._csrf_key = csrf_key
        self._origins = origins

    def parse_refresh(self, value: str) -> RefreshSecret:
        try:
            parsed = parse_credential(value, "refresh")
        except InvalidCredential:
            raise AuthenticationFailed from None
        return RefreshSecret(parsed.id, parsed.digest, parsed.value)

    def new_refresh(self) -> RefreshSecret:
        parsed = issue_credential("refresh")
        return RefreshSecret(parsed.id, parsed.digest, parsed.value)

    def matches(self, supplied: RefreshSecret, expected: bytes) -> bool:
        return len(expected) == 32 and hmac.compare_digest(supplied.digest, expected)

    def check_origin(self, origin: str) -> None:
        if origin not in self._origins:
            raise AuthenticationCsrfFailed

    def check_csrf(self, session: SessionState, supplied: str) -> None:
        if (
            not supplied.isascii()
            or len(supplied) != 43
            or not hmac.compare_digest(
                session_csrf(self._csrf_key, session.id, session.csrf_nonce), supplied
            )
        ):
            raise AuthenticationCsrfFailed

    def issue_access(self, user_id: UUID, session_id: UUID) -> str:
        return self._tokens.issue(user_id, session_id)

    def csrf_value(self, session: SessionState) -> str:
        return session_csrf(self._csrf_key, session.id, session.csrf_nonce)
