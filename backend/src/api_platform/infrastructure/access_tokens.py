"""Strict RS256 access-token adapter; database authorization is a separate step."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, RSAPublicKey


class InvalidAccessToken(ValueError):
    def __init__(self) -> None:
        super().__init__("Invalid access token")


@dataclass(frozen=True)
class AccessIdentity:
    user_id: UUID
    session_id: UUID
    token_id: UUID
    issued_at: int
    expires_at: int


class RS256AccessTokens:
    def __init__(
        self,
        *,
        private_key: str,
        public_keys: Mapping[str, str],
        active_kid: str,
        issuer: str,
        audience: str,
    ) -> None:
        if not issuer or not audience or active_kid not in public_keys or not public_keys:
            raise ValueError("Invalid access signing configuration")
        try:
            private = serialization.load_pem_private_key(private_key.encode(), password=None)
            if not isinstance(private, RSAPrivateKey) or private.key_size < 2048:
                raise ValueError
            keys: dict[str, RSAPublicKey] = {}
            for kid, pem in public_keys.items():
                key = serialization.load_pem_public_key(pem.encode())
                if (
                    not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", kid)
                    or not isinstance(key, RSAPublicKey)
                    or key.key_size < 2048
                ):
                    raise ValueError
                keys[kid] = key
            if keys[active_kid].public_numbers() != private.public_key().public_numbers():
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError("Invalid access signing configuration") from None
        self._private = private
        self._keys = keys
        self._kid = active_kid
        self._issuer = issuer
        self._audience = audience

    def issue(self, user_id: UUID, session_id: UUID) -> str:
        now = int(datetime.now(UTC).timestamp())
        return jwt.encode(
            {
                "iss": self._issuer,
                "aud": self._audience,
                "sub": str(user_id),
                "sid": str(session_id),
                "jti": str(uuid4()),
                "iat": now,
                "nbf": now,
                "exp": now + 600,
                "token_use": "access",
            },
            self._private,
            algorithm="RS256",
            headers={"typ": "at+jwt", "kid": self._kid},
        )

    def verify(self, encoded: str) -> AccessIdentity:
        if len(encoded) > 8192:
            raise InvalidAccessToken
        try:
            header = jwt.get_unverified_header(encoded)
            if set(header) != {"alg", "typ", "kid"}:
                raise InvalidAccessToken
            kid = header["kid"]
            if (
                header["alg"] != "RS256"
                or header["typ"] != "at+jwt"
                or not isinstance(kid, str)
                or kid not in self._keys
            ):
                raise InvalidAccessToken
            claims = jwt.decode(
                encoded,
                self._keys[kid],
                algorithms=["RS256"],
                issuer=self._issuer,
                audience=self._audience,
                leeway=30,
                options={
                    "require": [
                        "iss",
                        "aud",
                        "sub",
                        "sid",
                        "jti",
                        "iat",
                        "nbf",
                        "exp",
                        "token_use",
                    ],
                    "strict_aud": True,
                    # Validate types before arithmetic; bool/string/NaN must not be coerced.
                    "verify_iat": False,
                    "verify_nbf": False,
                    "verify_exp": False,
                },
            )
            if claims["token_use"] != "access":
                raise InvalidAccessToken
            times = [claims[name] for name in ("iat", "nbf", "exp")]
            if any(type(value) is not int for value in times):
                raise InvalidAccessToken
            issued, valid_from, expires = times
            now = int(datetime.now(UTC).timestamp())
            if (
                not 0 <= issued <= valid_from < expires
                or expires - issued > 600
                or issued > now + 30
                or valid_from > now + 30
                or expires <= now - 30
            ):
                raise InvalidAccessToken
            identifiers = []
            for name in ("sub", "sid", "jti"):
                value = claims[name]
                if not isinstance(value, str):
                    raise InvalidAccessToken
                identifier = UUID(value)
                if str(identifier) != value:
                    raise InvalidAccessToken
                identifiers.append(identifier)
            return AccessIdentity(identifiers[0], identifiers[1], identifiers[2], issued, expires)
        except (jwt.PyJWTError, ValueError, TypeError, KeyError):
            raise InvalidAccessToken from None
