"""Assemble publication use cases with existing credential and crypto adapters."""

from uuid import UUID

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_publications import (
    Publication,
    PublicationFilter,
    PublicationService,
    PublicationStatus,
)
from api_platform.application.data_types import DataActor
from api_platform.bootstrap.data_operations import ComposedDataTypeOperations, available
from api_platform.bootstrap.resources import Resources
from api_platform.infrastructure.data_json import decode_payload
from api_platform.infrastructure.data_publications import SqlPublicationWork


class ComposedPublicationOperations:
    def __init__(self, resources: Resources, authenticator: ComposedDataTypeOperations) -> None:
        if resources.data is None:
            raise DataUnavailableError()
        self._authenticator = authenticator
        self._service = PublicationService(
            lambda: SqlPublicationWork(resources.sessions), resources.data, decode_payload
        )

    async def actor(self, bearer: str) -> DataActor:
        return await self._authenticator.actor(bearer)

    async def preflight(self, actor: DataActor) -> None:
        await available(self._service.preflight(actor))

    async def page(
        self, actor: DataActor, filters: PublicationFilter
    ) -> tuple[list[Publication], int]:
        return await available(self._service.page(actor, filters))

    async def get(self, actor: DataActor, identifier: UUID) -> Publication:
        return await available(self._service.get(actor, identifier))

    async def set_status(
        self,
        actor: DataActor,
        identifier: UUID,
        expected: int,
        target: PublicationStatus,
        request_id: str,
    ) -> tuple[Publication, bool]:
        return await available(
            self._service.set_status(actor, identifier, expected, target, request_id)
        )
