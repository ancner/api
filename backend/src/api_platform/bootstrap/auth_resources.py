"""Per-lifespan identity adapters, eagerly validated without database/network I/O."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace

from pydantic import SecretBytes

from api_platform.bootstrap.auth_settings import AuthSettings
from api_platform.bootstrap.resources import Resources, open_resources
from api_platform.bootstrap.settings import Settings
from api_platform.infrastructure.access_tokens import RS256AccessTokens
from api_platform.infrastructure.passwords import Argon2Passwords, PasswordWorker


@dataclass(frozen=True)
class IdentityResources:
    access_tokens: RS256AccessTokens
    passwords: Argon2Passwords
    csrf_key: SecretBytes
    allowed_origins: tuple[str, ...]
    development_cookie_insecure: bool


@asynccontextmanager
async def open_identity_resources(config: AuthSettings) -> AsyncIterator[IdentityResources]:
    tokens = config.access_tokens()
    worker = PasswordWorker()
    try:
        yield IdentityResources(
            tokens,
            Argon2Passwords(worker),
            SecretBytes(config.csrf_bytes()),
            tuple(config.allowed_origins),
            config.development_cookie_insecure,
        )
    finally:
        await worker.aclose()


@asynccontextmanager
async def open_app_resources(settings: Settings) -> AsyncIterator[Resources]:
    config = AuthSettings(environment=settings.environment)
    async with open_identity_resources(config) as identity:
        async with open_resources(settings) as resources:
            yield replace(resources, identity=identity)
