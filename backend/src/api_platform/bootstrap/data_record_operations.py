"""Compose ingestion without duplicating credential verification or lock policy."""

from uuid import UUID

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_records import RecordMetadata, RecordService
from api_platform.application.data_types import DataActor
from api_platform.bootstrap.data_operations import ComposedDataTypeOperations, available
from api_platform.bootstrap.resources import Resources
from api_platform.domain.data_rules import Json
from api_platform.infrastructure.data_json import JcsCanonicalizer
from api_platform.infrastructure.data_records import SqlRecordWork


class ComposedRecordOperations:
    def __init__(self, resources: Resources, authenticator: ComposedDataTypeOperations) -> None:
        if resources.data is None:
            raise DataUnavailableError()
        self._authenticator = authenticator
        self._service = RecordService(
            lambda: SqlRecordWork(resources.sessions), resources.data, JcsCanonicalizer()
        )

    async def actor(self, bearer: str) -> DataActor:
        return await self._authenticator.actor(bearer)

    async def preflight(self, actor: DataActor) -> None:
        await available(self._service.preflight(actor))

    async def submit(
        self,
        actor: DataActor,
        type_id: UUID,
        submission_id: UUID,
        payload: dict[str, Json],
        request_id: str,
    ) -> RecordMetadata:
        return await available(
            self._service.submit(actor, type_id, submission_id, payload, request_id)
        )
