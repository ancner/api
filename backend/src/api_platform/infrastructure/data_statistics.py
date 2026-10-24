"""One SQL snapshot per aggregate; no payload reads or business row locks."""

from typing import Any
from uuid import UUID

import sqlalchemy as sa

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_statistics import (
    StatisticFilter,
    StatisticKind,
    StatisticSnapshot,
)
from api_platform.application.data_types import DataActor
from api_platform.application.identity_tokens import StoredToken, TokenSession, TokenUser
from api_platform.infrastructure.claim_schema import data_claim_requests, data_publications
from api_platform.infrastructure.data_schema import data_records
from api_platform.infrastructure.data_types import SqlDataTypeRepository
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork


def statistic_query(
    kind: StatisticKind, filters: StatisticFilter, subject: UUID | None
) -> sa.Select[tuple[object, ...]]:
    if kind == "claims" and subject is None:
        raise DataUnavailableError()
    table = {
        "records": data_records,
        "publications": data_publications,
        "claims": data_claim_requests,
    }[kind]
    columns: list[sa.ColumnElement[Any]] = [
        sa.func.count().label("total"),
        sa.func.statement_timestamp(type_=sa.DateTime(timezone=True)).label("as_of"),
    ]
    if kind != "records":
        field = table.c.status if kind == "publications" else table.c.outcome
        values = (
            ("published", "withdrawn") if kind == "publications" else ("allocated", "no_candidate")
        )
        columns.extend(sa.func.count().filter(field == value).label(value) for value in values)
    query = (
        sa.select(*columns)
        .select_from(table)
        .where(
            table.c.created_at >= filters.created_from,
            table.c.created_at < filters.created_to,
        )
    )
    if filters.type_id is not None:
        field = table.c.requested_type_id if kind == "claims" else table.c.type_id
        query = query.where(field == filters.type_id)
    if subject is not None:
        field = table.c.subject_id if kind == "claims" else table.c.owner_id
        query = query.where(field == subject)
    return query


class SqlStatisticRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work

    async def identity(
        self, actor: DataActor
    ) -> tuple[TokenUser | None, TokenSession | StoredToken | None]:
        # Preserve the existing shared credential locks, not locks on aggregate rows.
        return await SqlDataTypeRepository(self._work).identity(actor)

    async def aggregate(
        self, kind: StatisticKind, filters: StatisticFilter, subject: UUID | None
    ) -> StatisticSnapshot:
        row = (
            (await self._work.session.execute(statistic_query(kind, filters, subject)))
            .mappings()
            .one()
        )
        return StatisticSnapshot(
            row["as_of"], {key: value for key, value in row.items() if key != "as_of"}
        )


class SqlStatisticWork(SqlAlchemyUnitOfWork):
    @property
    def statistics(self) -> SqlStatisticRepository:
        return SqlStatisticRepository(self)
