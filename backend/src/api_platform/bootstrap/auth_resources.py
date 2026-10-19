"""Per-lifespan identity adapters, eagerly validated without database/network I/O."""

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace

from pydantic import SecretBytes

from api_platform.bootstrap.auth_settings import AuthSettings
from api_platform.bootstrap.data_settings import DataSettings
from api_platform.bootstrap.resources import Resources, open_resources
from api_platform.bootstrap.settings import Settings
from api_platform.bootstrap.task_settings import TaskSettings
from api_platform.infrastructure.access_tokens import RS256AccessTokens
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer
from api_platform.infrastructure.data_keys import validate_bindings
from api_platform.infrastructure.passwords import Argon2Passwords, PasswordWorker
from api_platform.infrastructure.task_crypto import AeadTaskProtector
from api_platform.infrastructure.task_keys import validate_task_bindings


@dataclass(frozen=True)
class IdentityResources:
    access_tokens: RS256AccessTokens
    passwords: Argon2Passwords
    csrf_key: SecretBytes
    allowed_origins: tuple[str, ...]
    development_cookie_insecure: bool
    dummy_password_hash: str = field(repr=False)


@asynccontextmanager
async def open_identity_resources(config: AuthSettings) -> AsyncIterator[IdentityResources]:
    tokens = config.access_tokens()
    worker = PasswordWorker()
    try:
        passwords = Argon2Passwords(worker)
        dummy = await passwords.hash(secrets.token_hex(32), "anonymous_dummy")
        yield IdentityResources(
            tokens,
            passwords,
            SecretBytes(config.csrf_bytes()),
            tuple(config.allowed_origins),
            config.development_cookie_insecure,
            dummy,
        )
    finally:
        await worker.aclose()


@asynccontextmanager
async def open_app_resources(settings: Settings) -> AsyncIterator[Resources]:
    config = AuthSettings(environment=settings.environment)
    data_config = DataSettings()
    data_keys = data_config.key_ring() if data_config.enabled else None
    task_keys = TaskSettings().key_ring() if settings.device_tasks_enabled else None
    async with open_identity_resources(config) as identity:
        async with open_resources(settings) as resources:
            data = None
            if data_keys is not None:
                async with resources.sessions() as session, session.begin():
                    await validate_bindings(session, data_keys)
                data = AeadDataProtector(data_keys, JcsCanonicalizer())
            tasks = None
            if task_keys is not None:
                async with resources.sessions() as session, session.begin():
                    await validate_task_bindings(session, task_keys)
                tasks = AeadTaskProtector(task_keys, JcsCanonicalizer())
            yield replace(resources, identity=identity, data=data, tasks=tasks)
