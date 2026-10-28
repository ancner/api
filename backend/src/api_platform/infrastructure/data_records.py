"""Targeted fingerprint conflict and named unique-violation classification."""

from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from api_platform.application.data_records import Insertion, RecordCandidate, RecordMetadata
from api_platform.application.data_states import AccessContext
from api_platform.application.data_types import DataActor, DataType
from api_platform.application.identity_tokens import StoredToken, TokenSession, TokenUser
from api_platform.infrastructure.data_schema import data_records
from api_platform.infrastructure.data_states import SqlStateRepository
from api_platform.infrastructure.data_types import SqlDataTypeRepository
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import security_audit_events
from api_platform.infrastructure.status_schema import data_record_states


def unique_constraint(error: IntegrityError) -> str | None:
    original = error.orig
    if getattr(original, "sqlstate", None) != "23505":
        return None
    native = getattr(original, "__cause__", None)
    value = getattr(native, "constraint_name", None)
    return value if isinstance(value, str) else None


class SqlRecordRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work
        self._types = SqlDataTypeRepository(work)

    async def identity(
        self, actor: DataActor
    ) -> tuple[TokenUser | None, TokenSession | StoredToken | None]:
        return await self._types.identity(actor)

    async def type(self, identifier: UUID) -> DataType | None:
        return await self._types.get(identifier)

    async def access(self, actor: DataActor, type_id: UUID) -> AccessContext:
        return await SqlStateRepository(self._work).access(actor, type_id)

    async def next_sequence(self, type_id: UUID) -> int:
        return await self._types.next_sequence(type_id)

    async def _existing(self, candidate: RecordCandidate, otherwise: Insertion) -> Insertion:
        meta = candidate.metadata
        # Classification only; these reads are never used to guarantee uniqueness.
        query = sa.select(data_records.c.id).where(
            data_records.c.owner_id == meta.owner_id,
            data_records.c.submission_id == meta.submission_id,
        )
        if await self._work.session.scalar(query) is not None:
            return "submission"
        if otherwise == "nonce":
            query = sa.select(data_records.c.id).where(
                data_records.c.type_id == meta.type_id,
                data_records.c.fingerprint == candidate.context.fingerprint,
            )
            if await self._work.session.scalar(query) is not None:
                return "duplicate"
        return otherwise

    async def insert(self, candidate: RecordCandidate) -> Insertion:
        meta, context, encrypted = candidate.metadata, candidate.context, candidate.encrypted
        try:
            async with self._work.session.begin_nested():
                saved = await self._work.session.scalar(
                    insert(data_records)
                    .values(
                        id=meta.id,
                        type_id=meta.type_id,
                        owner_id=meta.owner_id,
                        submission_id=meta.submission_id,
                        seq=meta.seq,
                        version=1,
                        updated_at=meta.created_at,
                        fingerprint=context.fingerprint,
                        encryption_purpose="encryption",
                        encryption_key_id=context.encryption_key_id,
                        nonce=encrypted.nonce,
                        ciphertext=encrypted.ciphertext,
                        payload_format=context.format_version,
                        projection=meta.projection,
                        created_at=meta.created_at,
                    )
                    .on_conflict_do_nothing(constraint="uq_data_records_fingerprint")
                    .returning(data_records.c.id)
                )
                if saved is not None:
                    await self._work.session.execute(
                        data_record_states.insert().values(
                            record_id=meta.id,
                            type_id=meta.type_id,
                            status="unused",
                            claim_count=0,
                            created_at=meta.created_at,
                            updated_at=meta.created_at,
                        )
                    )
        except IntegrityError as error:
            constraint = unique_constraint(error)
            if constraint == "uq_data_records_submission":
                return "submission"
            if constraint == "uq_data_records_nonce":
                return await self._existing(candidate, "nonce")
            raise
        return "inserted" if saved is not None else await self._existing(candidate, "duplicate")

    async def audit(self, metadata: RecordMetadata, principal: str, request_id: str) -> None:
        await self._work.session.execute(
            security_audit_events.insert().values(
                id=uuid4(),
                actor_id=metadata.owner_id,
                actor_type=principal,
                action="data.submit",
                target_id=metadata.id,
                outcome="success",
                occurred_at=metadata.created_at,
                request_id=request_id,
                details={},
            )
        )


class SqlRecordWork(SqlAlchemyUnitOfWork):
    @property
    def records(self) -> SqlRecordRepository:
        return SqlRecordRepository(self)
