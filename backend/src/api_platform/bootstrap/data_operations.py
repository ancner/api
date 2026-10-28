"""Compose type use cases, verifying Bearer credentials before application revalidation."""

from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Literal, TypeVar
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from api_platform.application.data_claims import ClaimRequestRace, ClaimTransactionAborted
from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_types import DataActor, DataType, DataTypeService
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import authenticate_token
from api_platform.bootstrap.resources import Resources
from api_platform.domain.data_rules import DataPolicy
from api_platform.infrastructure.access_tokens import InvalidAccessToken
from api_platform.infrastructure.data_types import SqlDataTypeWork
from api_platform.infrastructure.token_limiter import RedisTokenLimiter
from api_platform.infrastructure.token_security import CredentialTokenSecurity

T = TypeVar("T")


async def available(operation: Awaitable[T]) -> T:
    try:
        return await operation
    except (SQLAlchemyError, TimeoutError, OSError, ClaimRequestRace, ClaimTransactionAborted):
        raise DataUnavailableError() from None


class ComposedDataTypeOperations:
    def __init__(self, resources: Resources) -> None:
        if resources.identity is None or resources.data is None:
            raise DataUnavailableError()
        self._resources = resources
        self._jwt = resources.identity.access_tokens
        self._security = CredentialTokenSecurity()
        self._limiter = RedisTokenLimiter(resources.redis)
        self._service = DataTypeService(
            lambda: SqlDataTypeWork(resources.sessions), resources.data.active_dedup_key_id
        )

    async def actor(self, bearer: str) -> DataActor:
        if bearer.startswith("apt1."):
            proof = self._security.parse(bearer)
            identity = await available(
                authenticate_token(
                    self._resources.token_work, self._security, self._limiter, value=bearer
                )
            )
            return DataActor(identity.user_id, identity.token_id, token=True, digest=proof.digest)
        try:
            identity_jwt = self._jwt.verify(bearer)
        except InvalidAccessToken:
            raise AuthenticationFailed() from None
        return DataActor(
            identity_jwt.user_id,
            identity_jwt.session_id,
            access_expires_at=datetime.fromtimestamp(identity_jwt.expires_at, UTC),
        )

    async def preflight(self, actor: DataActor) -> None:
        await available(self._service.preflight(actor))

    async def page(self, actor: DataActor, page: int, size: int) -> tuple[list[DataType], int]:
        return await available(self._service.page(actor, page, size))

    async def get(self, actor: DataActor, identifier: UUID) -> DataType:
        return await available(self._service.get(actor, identifier))

    async def create(
        self,
        actor: DataActor,
        code: str,
        name: str,
        policy: DataPolicy,
        request_id: str,
        seq_start: int = 1,
        route: str = "open",
    ) -> DataType:
        return await available(
            self._service.create(actor, code, name, policy, request_id, seq_start, route)
        )

    async def edit(
        self, actor: DataActor, identifier: UUID, expected: int, policy: DataPolicy, request_id: str
    ) -> DataType:
        return await available(self._service.edit(actor, identifier, expected, policy, request_id))

    async def rename(
        self, actor: DataActor, identifier: UUID, expected: int, name: str, request_id: str
    ) -> DataType:
        return await available(self._service.rename(actor, identifier, expected, name, request_id))

    async def delete(
        self, actor: DataActor, identifier: UUID, delete_data: bool, request_id: str
    ) -> int:
        return await available(self._service.delete(actor, identifier, delete_data, request_id))

    async def status(
        self,
        actor: DataActor,
        identifier: UUID,
        expected: int,
        target: Literal["active", "paused"],
        request_id: str,
    ) -> DataType:
        return await available(
            self._service.status(actor, identifier, expected, target, request_id)
        )
