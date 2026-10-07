"""Reuse the approved purpose-separated credential primitives for API tokens."""

import hmac

from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import TokenSecret
from api_platform.infrastructure.credentials import (
    InvalidCredential,
    issue_credential,
    parse_credential,
)


class CredentialTokenSecurity:
    def parse(self, value: str) -> TokenSecret:
        try:
            token = parse_credential(value, "api_token")
        except InvalidCredential:
            raise AuthenticationFailed from None
        return TokenSecret(token.id, token.digest, token.value)

    def new(self) -> TokenSecret:
        token = issue_credential("api_token")
        return TokenSecret(token.id, token.digest, token.value)

    def matches(self, secret: TokenSecret, digest: bytes) -> bool:
        return len(digest) == 32 and hmac.compare_digest(secret.digest, digest)
