"""Required environment-backed identity configuration; no generated fallback secrets."""

import base64
import ipaddress
import re
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from api_platform.infrastructure.access_tokens import RS256AccessTokens


class AuthSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="API_AUTH_", env_file=None, extra="ignore", hide_input_in_errors=True
    )

    environment: Literal["development", "test", "production"]
    jwt_private_key: SecretStr
    jwt_public_keys: dict[str, SecretStr] = Field(min_length=1, max_length=20)
    jwt_active_kid: str = Field(min_length=1, max_length=64)
    jwt_issuer: str = Field(min_length=1, max_length=256)
    jwt_audience: str = Field(min_length=1, max_length=256)
    csrf_key: SecretStr
    allowed_origins: list[str] = Field(min_length=1, max_length=20)
    development_cookie_insecure: bool = False

    @field_validator("jwt_issuer", "jwt_audience")
    @classmethod
    def validate_identifier(cls, value: str) -> str:
        if value != value.strip() or any(ord(char) < 32 for char in value):
            raise ValueError("Invalid identity configuration identifier")
        return value

    @field_validator("csrf_key")
    @classmethod
    def validate_csrf_key(cls, value: SecretStr) -> SecretStr:
        try:
            raw = value.get_secret_value()
            if len(raw) > 172:
                raise ValueError
            decoded = base64.b64decode(raw, altchars=b"-_", validate=True)
            if not 32 <= len(decoded) <= 128:
                raise ValueError
            if base64.urlsafe_b64encode(decoded).decode() != raw:
                raise ValueError
        except (ValueError, UnicodeError):
            raise ValueError("Invalid CSRF key configuration") from None
        return value

    @model_validator(mode="after")
    def validate_origins(self) -> Self:
        if self.development_cookie_insecure and self.environment == "production":
            raise ValueError("Development cookies are forbidden in production")
        for origin in self.allowed_origins:
            try:
                if not origin.isascii() or any(ord(char) <= 32 for char in origin):
                    raise ValueError
                parsed = urlsplit(origin)
                if (
                    parsed.scheme not in {"http", "https"}
                    or not parsed.hostname
                    or parsed.username is not None
                    or parsed.password is not None
                    or parsed.path
                    or parsed.query
                    or parsed.fragment
                    or "*" in origin
                    or (parsed.port is not None and not 1 <= parsed.port <= 65535)
                ):
                    raise ValueError
                host = parsed.hostname
                if ":" in host:
                    ipaddress.IPv6Address(host)
                    host = f"[{host}]"
                elif len(host) > 253 or any(
                    not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in host.split(".")
                ):
                    raise ValueError
                port = parsed.port
                suffix = f":{port}" if port is not None else ""
                if origin != f"{parsed.scheme}://{host}{suffix}":
                    raise ValueError
                if parsed.scheme == "http" and (
                    not self.development_cookie_insecure
                    or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
                ):
                    raise ValueError
            except ValueError:
                raise ValueError("Invalid allowed Origin configuration") from None
        if len(set(self.allowed_origins)) != len(self.allowed_origins):
            raise ValueError("Duplicate allowed Origin configuration")
        return self

    def access_tokens(self) -> RS256AccessTokens:
        return RS256AccessTokens(
            private_key=self.jwt_private_key.get_secret_value(),
            public_keys={kid: pem.get_secret_value() for kid, pem in self.jwt_public_keys.items()},
            active_kid=self.jwt_active_kid,
            issuer=self.jwt_issuer,
            audience=self.jwt_audience,
        )

    def csrf_bytes(self) -> bytes:
        return base64.urlsafe_b64decode(self.csrf_key.get_secret_value())
