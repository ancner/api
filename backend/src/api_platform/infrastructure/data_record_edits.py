"""Persistence for record edits: compare-and-swap replacement, deletion, lookup; no commits."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from api_platform.application.data_record_edits import Replacement
from api_platform.application.data_records import RecordCandidate
from api_platform.application.data_types import DataActor, DataType
from api_platform.application.identity_tokens import StoredToken, TokenSession, TokenUser
from api_platform.infrastructure.claim_schema import data_claim_requests, data_publications
from api_platform.infrastructure.data_queries import SqlQueryRepository
from api_platform.infrastructure.data_records import unique_constraint
from api_platform.infrastructure.data_schema import data_records
from api_platform.infrastructure.data_types import SqlDataTypeRepository
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import security_audit_events
from api_platform.infrastructure.status_schema import data_record_states


def violated(error: IntegrityError) -> str:
    """Which unique constraint failed, on PostgreSQL by name and on SQLite by message."""
    name = unique_constraint(error)
    if name:
        return name
    text = str(error.orig)
    return "nonce" if "nonce" in text else "fingerprint" if "fingerprint" in text else ""


class SqlEditRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work
        self._types = SqlDataTypeRepository(work)

    async def identity(
        self, actor: DataActor
    ) -> tuple[TokenUser | None, TokenSession | StoredToken | None]:
        return await self._types.identity(actor)

    async def type(self, identifier: UUID) -> DataType | None:
        return await self._types.get(identifier)

    async def source(self, record_id: UUID) -> RecordCandidate | None:
        return await SqlQueryRepository(self._work).encrypted(record_id, None)

    async def replace(
        self, candidate: RecordCandidate, expected_version: int, now: datetime
    ) -> Replacement:
        meta, context, encrypted = candidate.metadata, candidate.context, candidate.encrypted
        try:
            async with self._work.session.begin_nested():
                saved = await self._work.session.scalar(
                    data_records.update()
                    .where(data_records.c.id == meta.id, data_records.c.version == expected_version)
                    .values(
                        fingerprint=context.fingerprint,
                        encryption_key_id=context.encryption_key_id,
                        nonce=encrypted.nonce,
                        ciphertext=encrypted.ciphertext,
                        projection=meta.projection,
                        version=meta.version,
                        updated_at=now,
                    )
                    .returning(data_records.c.id)
                )
        except IntegrityError as error:
            return "nonce" if "nonce" in violated(error) else "duplicate"
        return "replaced" if saved is not None else "stale"

    async def by_fingerprint(self, type_id: UUID, fingerprint: bytes) -> UUID | None:
        return await self._work.session.scalar(
            sa.select(data_records.c.id).where(
                data_records.c.type_id == type_id, data_records.c.fingerprint == fingerprint
            )
        )

    async def _remove(self, record_filter: sa.ColumnElement[bool], type_id: UUID) -> int:
        session = self._work.session
        ids = sa.select(data_records.c.id).where(record_filter, data_records.c.type_id == type_id)
        await session.execute(
            data_claim_requests.delete().where(data_claim_requests.c.record_id.in_(ids))
        )
        await session.execute(
            data_publications.delete().where(data_publications.c.record_id.in_(ids))
        )
        await session.execute(
            data_record_states.delete().where(data_record_states.c.record_id.in_(ids))
        )
        result = await session.execute(
            data_records.delete().where(record_filter, data_records.c.type_id == type_id)
        )
        return int(result.rowcount or 0)  # type: ignore[attr-defined]

    async def delete_records(self, type_id: UUID, ids: list[UUID]) -> int:
        return await self._remove(data_records.c.id.in_(ids), type_id)

    async def clear_records(self, type_id: UUID) -> int:
        return await self._remove(sa.true(), type_id)

    async def audit(
        self,
        actor: DataActor,
        principal: str,
        action: str,
        target: UUID,
        details: dict[str, object],
        request_id: str,
    ) -> None:
        await self._work.session.execute(
            security_audit_events.insert().values(
                id=uuid4(),
                actor_id=actor.user_id,
                actor_type=principal,
                action=action,
                target_id=target,
                outcome="success",
                occurred_at=datetime.now(UTC),
                request_id=request_id,
                details=details,
            )
        )


class SqlEditWork(SqlAlchemyUnitOfWork):
    @property
    def edits(self) -> SqlEditRepository:
        return SqlEditRepository(self)
