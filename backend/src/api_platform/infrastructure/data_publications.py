"""Publication locks and named conflict mapping; commits belong to the service."""

from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from api_platform.application.data_publications import (
    Publication,
    PublicationConflict,
    PublicationFilter,
)
from api_platform.application.data_records import RecordCandidate
from api_platform.application.data_types import DataActor, DataType
from api_platform.application.identity_tokens import StoredToken, TokenSession, TokenUser
from api_platform.domain.claim_rules import CLAIM_IDENTITY_VERSION
from api_platform.infrastructure.claim_schema import data_claim_requests, data_publications
from api_platform.infrastructure.data_queries import SqlQueryRepository
from api_platform.infrastructure.data_records import unique_constraint
from api_platform.infrastructure.data_types import SqlDataTypeRepository
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import security_audit_events


class SqlPublicationRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work

    async def identity(
        self, actor: DataActor
    ) -> tuple[TokenUser | None, TokenSession | StoredToken | None]:
        return await SqlDataTypeRepository(self._work).identity(actor)

    async def source(self, identifier: UUID) -> RecordCandidate | None:
        return await SqlQueryRepository(self._work).encrypted(identifier, None)

    async def type(self, identifier: UUID) -> DataType | None:
        return await SqlDataTypeRepository(self._work).get(identifier)

    @staticmethod
    def _value(row: sa.RowMapping) -> Publication:
        return Publication(
            *(
                row[key]
                for key in (
                    "record_id",
                    "type_id",
                    "status",
                    "revision",
                    "created_at",
                    "updated_at",
                    "creator_id",
                    "last_actor_id",
                    "distribution_fingerprint",
                )
            )
        )

    async def get(self, identifier: UUID, *, lock: bool = False) -> Publication | None:
        query = sa.select(data_publications).where(data_publications.c.record_id == identifier)
        if lock:
            query = query.with_for_update()
        row = (await self._work.session.execute(query)).mappings().one_or_none()
        return None if row is None else self._value(row)

    async def page(self, filters: PublicationFilter) -> tuple[list[Publication], int]:
        conditions = []
        if filters.type_id is not None:
            conditions.append(data_publications.c.type_id == filters.type_id)
        if filters.status is not None:
            conditions.append(data_publications.c.status == filters.status)
        selected = (
            sa.select(data_publications)
            .where(*conditions)
            .order_by(data_publications.c.created_at.desc(), data_publications.c.record_id.desc())
            .offset((filters.page - 1) * filters.page_size)
            .limit(filters.page_size)
            .subquery()
        )
        total = (
            sa.select(sa.func.count().label("total"))
            .select_from(data_publications)
            .where(*conditions)
            .subquery()
        )
        rows = (
            (
                await self._work.session.execute(
                    sa.select(selected, total.c.total)
                    .select_from(total.outerjoin(selected, sa.true()))
                    .order_by(selected.c.created_at.desc(), selected.c.record_id.desc())
                )
            )
            .mappings()
            .all()
        )
        return [self._value(row) for row in rows if row["record_id"] is not None], int(
            rows[0]["total"]
        )

    async def allocated(self, identifier: UUID) -> bool:
        return bool(
            await self._work.session.scalar(
                sa.select(sa.exists().where(data_claim_requests.c.record_id == identifier))
            )
        )

    async def create(self, value: Publication) -> None:
        try:
            await self._work.session.execute(
                data_publications.insert().values(
                    record_id=value.record_id,
                    type_id=value.type_id,
                    distribution_fingerprint=value.fingerprint,
                    identity_version=CLAIM_IDENTITY_VERSION,
                    status=value.status,
                    revision=value.revision,
                    creator_id=value.creator_id,
                    last_actor_id=value.last_actor_id,
                    created_at=value.created_at,
                    updated_at=value.updated_at,
                    withdrawn_at=None,
                )
            )
        except IntegrityError as error:
            constraint = unique_constraint(error)
            if constraint == "uq_data_publications_identity":
                raise PublicationConflict("DATA_PUBLICATION_DUPLICATE") from None
            if constraint == "pk_data_publications":
                raise PublicationConflict() from None
            raise

    async def update(self, value: Publication) -> None:
        await self._work.session.execute(
            data_publications.update()
            .where(data_publications.c.record_id == value.record_id)
            .values(
                status=value.status,
                revision=value.revision,
                updated_at=value.updated_at,
                last_actor_id=value.last_actor_id,
                withdrawn_at=value.updated_at if value.status == "withdrawn" else None,
            )
        )

    async def audit(self, actor: DataActor, value: Publication, request_id: str) -> None:
        await self._work.session.execute(
            security_audit_events.insert().values(
                id=uuid4(),
                actor_id=actor.user_id,
                actor_type="human",
                action="data.publish." + value.status,
                target_id=value.record_id,
                outcome="success",
                occurred_at=value.updated_at,
                request_id=request_id,
                details={"revision": value.revision, "status": value.status},
            )
        )


class SqlPublicationWork(SqlAlchemyUnitOfWork):
    @property
    def publications(self) -> SqlPublicationRepository:
        return SqlPublicationRepository(self)
