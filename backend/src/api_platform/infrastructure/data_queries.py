"""SQL-filtered visibility and one-statement metadata pagination snapshots."""

import json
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
from api_platform.infrastructure.status_schema import data_record_states

METADATA_COLUMNS = (
    "id",
    "type_id",
    "owner_id",
    "submission_id",
    "seq",
    "version",
    "updated_at",
    "created_at",
    "projection",
)


def _like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class SqlQueryRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work

    async def identity(
        self, actor: DataActor
    ) -> tuple[TokenUser | None, TokenSession | StoredToken | None]:
        return await SqlDataTypeRepository(self._work).identity(actor)

    @staticmethod
    def _metadata(row: sa.RowMapping) -> RecordMetadata:
        status = row["status"] if "status" in row else "unused"
        return RecordMetadata(
            row["id"],
            row["type_id"],
            row["owner_id"],
            row["submission_id"],
            row["created_at"],
            row["projection"],
            status=status or "unused",
            seq=row["seq"],
            version=row["version"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _source() -> sa.Join:
        state = data_record_states
        return data_records.outerjoin(state, state.c.record_id == data_records.c.id)

    @staticmethod
    def _columns() -> list[sa.ColumnElement[object]]:
        return [
            *(data_records.c[key] for key in METADATA_COLUMNS),
            sa.func.coalesce(data_record_states.c.status, "unused").label("status"),
        ]

    @staticmethod
    def _order(filters: RecordFilter) -> list[sa.ColumnElement[object]]:
        # A cursor needs the order it pages by; everything else keeps the creation order.
        if filters.after is not None:
            return [data_records.c.seq, data_records.c.id]
        if filters.descending:
            return [data_records.c.created_at.desc(), data_records.c.id.desc()]
        return [data_records.c.created_at, data_records.c.id]

    async def page(self, filters: RecordFilter) -> tuple[list[RecordMetadata], int]:
        conditions = []
        for name in ("type_id", "owner_id", "submission_id"):
            value = getattr(filters, name)
            if value is not None:
                conditions.append(data_records.c[name] == value)
        if filters.route_id is not None:
            conditions.append(
                data_records.c.type_id.in_(
                    sa.select(data_types.c.id).where(data_types.c.route_id == filters.route_id)
                )
            )
        if filters.created_from is not None:
            conditions.append(data_records.c.created_at >= filters.created_from)
        if filters.created_to is not None:
            conditions.append(data_records.c.created_at < filters.created_to)
        if filters.status is not None:
            conditions.append(
                sa.func.coalesce(data_record_states.c.status, "unused") == filters.status
            )
        if filters.search is not None:
            text = sa.cast(data_records.c.projection, sa.Text)
            # Rows written before readable-unicode storage keep escapes: match both forms.
            forms = sorted({filters.search, json.dumps(filters.search)[1:-1]})
            conditions.append(
                sa.or_(*(text.ilike(f"%{_like(form)}%", escape="\\") for form in forms))
            )
        if filters.after is not None:
            conditions.append(data_records.c.seq > filters.after)
        postgres = self._work.session.get_bind().dialect.name == "postgresql"
        for key, value in filters.where:
            element = data_records.c.projection[key]
            if postgres:
                # Compare JSON values themselves: casting the text of a row whose field holds
                # another type to float/boolean would make PostgreSQL fail the whole query.
                conditions.append(
                    element == sa.literal(value, type_=data_records.c.projection.type)
                )
            elif isinstance(value, bool):
                conditions.append(element.as_boolean() == value)
            elif isinstance(value, int | float):
                conditions.append(element.as_float() == float(value))
            else:
                conditions.append(element.as_string() == value)
        selected = (
            sa.select(*self._columns())
            .select_from(self._source())
            .where(*conditions)
            .order_by(*self._order(filters))
            .offset((filters.page - 1) * filters.page_size)
            .limit(filters.page_size)
            .subquery()
        )
        total = (
            sa.select(sa.func.count().label("total"))
            .select_from(self._source())
            .where(*conditions)
            .subquery()
        )
        rows = (
            (
                await self._work.session.execute(
                    sa.select(selected, total.c.total)
                    .select_from(total.outerjoin(selected, sa.true()))
                    .order_by(
                        *(
                            (selected.c.created_at.desc(), selected.c.id.desc())
                            if filters.descending
                            else (selected.c.created_at, selected.c.id)
                        )
                    )
                )
            )
            .mappings()
            .all()
        )
        return [self._metadata(row) for row in rows if row["id"] is not None], int(rows[0]["total"])

    async def get(self, identifier: UUID, owner: UUID | None) -> RecordMetadata | None:
        query = (
            sa.select(*self._columns())
            .select_from(self._source())
            .where(data_records.c.id == identifier)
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
