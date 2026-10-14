"""SQL-filtered visibility and one-statement metadata pagination snapshots."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import sqlalchemy as sa

from api_platform.application.data_crypto import EncryptedPayload, PayloadContext
from api_platform.application.data_queries import RecordFilter
from api_platform.application.data_records import RecordCandidate, RecordMetadata
from api_platform.application.data_types import DataActor
from api_platform.application.identity_tokens import StoredToken, TokenSession, TokenUser
from api_platform.infrastructure.data_schema import data_records, data_types
from api_platform.infrastructure.data_types import SqlDataTypeRepository
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import security_audit_events

METADATA_COLUMNS = ("id", "type_id", "owner_id", "submission_id", "created_at", "projection")


class SqlQueryRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work

    async def identity(
        self, actor: DataActor
    ) -> tuple[TokenUser | None, TokenSession | StoredToken | None]:
        return await SqlDataTypeRepository(self._work).identity(actor)

    @staticmethod
    def _metadata(row: sa.RowMapping) -> RecordMetadata:
        return RecordMetadata(*(row[key] for key in METADATA_COLUMNS))

    async def page(self, filters: RecordFilter) -> tuple[list[RecordMetadata], int]:
        conditions = []
        for name in ("type_id", "owner_id", "submission_id"):
            value = getattr(filters, name)
            if value is not None:
                conditions.append(data_records.c[name] == value)
        if filters.created_from is not None:
            conditions.append(data_records.c.created_at >= filters.created_from)
        if filters.created_to is not None:
            conditions.append(data_records.c.created_at < filters.created_to)
        selected = (
            sa.select(*(data_records.c[key] for key in METADATA_COLUMNS))
            .where(*conditions)
            .order_by(data_records.c.created_at, data_records.c.id)
            .offset((filters.page - 1) * filters.page_size)
            .limit(filters.page_size)
            .subquery()
        )
        total = (
            sa.select(sa.func.count().label("total"))
            .select_from(data_records)
            .where(*conditions)
            .subquery()
        )
        rows = (
            (
                await self._work.session.execute(
                    sa.select(selected, total.c.total)
                    .select_from(total.outerjoin(selected, sa.true()))
                    .order_by(selected.c.created_at, selected.c.id)
                )
            )
            .mappings()
            .all()
        )
        return [self._metadata(row) for row in rows if row["id"] is not None], int(rows[0]["total"])

    async def get(self, identifier: UUID, owner: UUID | None) -> RecordMetadata | None:
        query = sa.select(*(data_records.c[key] for key in METADATA_COLUMNS)).where(
            data_records.c.id == identifier
        )
        if owner is not None:
            query = query.where(data_records.c.owner_id == owner)
        row = (await self._work.session.execute(query)).mappings().one_or_none()
        return None if row is None else self._metadata(row)

    async def encrypted(self, identifier: UUID, owner: UUID | None) -> RecordCandidate | None:
        # Records are append-only; type definition/key binding is frozen before insertion.
        query = (
            sa.select(data_records, data_types.c.dedup_key_id)
            .join(data_types, data_records.c.type_id == data_types.c.id)
            .where(data_records.c.id == identifier)
        )
        if owner is not None:
            query = query.where(data_records.c.owner_id == owner)
        row = (await self._work.session.execute(query)).mappings().one_or_none()
        if row is None:
            return None
        context = PayloadContext(
            row["id"],
            row["type_id"],
            row["owner_id"],
            row["fingerprint"],
            row["encryption_key_id"],
            row["dedup_key_id"],
            row["payload_format"],
        )
        return RecordCandidate(
            self._metadata(row), context, EncryptedPayload(row["nonce"], row["ciphertext"])
        )

    async def audit(
        self, actor: UUID, metadata: RecordMetadata, principal: str, request_id: str
    ) -> None:
        await self._work.session.execute(
            security_audit_events.insert().values(
                id=uuid4(),
                actor_id=actor,
                actor_type=principal,
                action="data.payload.read",
                target_id=metadata.id,
                outcome="success",
                occurred_at=datetime.now(UTC),
                request_id=request_id,
                details={},
            )
        )


class SqlQueryWork(SqlAlchemyUnitOfWork):
    @property
    def queries(self) -> SqlQueryRepository:
        return SqlQueryRepository(self)
