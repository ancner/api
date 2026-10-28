"""Compose permanent claims with existing credentials, keys and bounded transactions."""

from typing import Literal
from uuid import UUID

from api_platform.application.data_claims import ClaimFilter, ClaimResult, ClaimService
from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_states import Order, StatusChange
from api_platform.application.data_types import DataActor
from api_platform.bootstrap.data_operations import ComposedDataTypeOperations, available
from api_platform.bootstrap.resources import Resources
from api_platform.domain.data_rules import Json
from api_platform.infrastructure.data_claims import claim_work
from api_platform.infrastructure.data_json import decode_payload


class ComposedClaimOperations:
    def __init__(self, resources: Resources, authenticator: ComposedDataTypeOperations) -> None:
        if resources.data is None:
            raise DataUnavailableError()
        self._authenticator = authenticator
        self._service = ClaimService(
            lambda: claim_work(resources.sessions), resources.data, decode_payload
        )

    async def actor(self, bearer: str) -> DataActor:
        return await self._authenticator.actor(bearer)

    async def preflight(self, actor: DataActor) -> None:
        await available(self._service.preflight(actor))

    async def allocate(
        self,
        actor: DataActor,
        type_id: UUID,
        request_id: UUID,
        correlation_id: str,
        order: Order | None = None,
    ) -> tuple[ClaimResult, bool]:
        return await available(
            self._service.allocate(actor, type_id, request_id, correlation_id, order)
        )

    async def report(
        self,
        actor: DataActor,
        claim_id: UUID,
        result: Literal["succeeded", "released"],
        correlation_id: str,
    ) -> StatusChange:
        return await available(self._service.report(actor, claim_id, result, correlation_id))

    async def page(self, actor: DataActor, filters: ClaimFilter) -> tuple[list[ClaimResult], int]:
        return await available(self._service.page(actor, filters))

    async def get(self, actor: DataActor, identifier: UUID) -> ClaimResult:
        return await available(self._service.get(actor, identifier))

    async def payload(self, actor: DataActor, identifier: UUID, request_id: str) -> dict[str, Json]:
        return await available(self._service.payload(actor, identifier, request_id))
