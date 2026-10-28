"""Claim allocation from record states (ADR-042); every claim stays recorded."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy import CursorResult
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api_platform.application.data_claims import (
    ClaimFilter,
    ClaimRequestRace,
    ClaimResult,
    ClaimTransactionAborted,
)
from api_platform.application.data_records import RecordCandidate
from api_platform.application.data_states import AccessContext, Order, Status, StatusChange
from api_platform.application.data_types import DataActor
from api_platform.application.identity_tokens import StoredToken, TokenSession, TokenUser
from api_platform.infrastructure.claim_schema import data_claim_requests
from api_platform.infrastructure.data_queries import SqlQueryRepository
from api_platform.infrastructure.data_records import unique_constraint
from api_platform.infrastructure.data_states import SqlStateRepository
from api_platform.infrastructure.data_types import SqlDataTypeRepository
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import security_audit_events
from api_platform.infrastructure.status_schema import data_record_states


def candidate_query(type_id: UUID, order: Order, repeat: bool) -> sa.Select[tuple[UUID]]:
    """Next record to hand out, locked so concurrent claimers receive different records.

    Repeat models rotate (least-claimed, least-recently-claimed first) so consecutive claims
    do not land on the same record; the configured order breaks ties.
    """
    state = data_record_states
    tie = (
        [sa.func.random()]
        if order == "random"
        else [
            state.c.created_at.desc() if order == "lifo" else state.c.created_at.asc(),
            state.c.record_id.desc() if order == "lifo" else state.c.record_id.asc(),
        ]
    )
    rotation = (
        [state.c.claim_count.asc(), sa.nulls_first(state.c.last_claimed_at.asc())] if repeat else []
    )
    return (
        sa.select(state.c.record_id)
        .where(state.c.type_id == type_id, state.c.status == "unused")
        .order_by(*rotation, *tie)
        .limit(1)
        .with_for_update(skip_locked=True)
    )


class SqlClaimRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work

    async def identity(
        self, actor: DataActor
    ) -> tuple[TokenUser | None, TokenSession | StoredToken | None]:
        return await SqlDataTypeRepository(self._work).identity(actor)

    @staticmethod
    def _value(row: sa.RowMapping) -> ClaimResult:
        return ClaimResult(
            *(
                row[key]
                for key in (
                    "id",
                    "request_id",
                    "requested_type_id",
                    "outcome",
                    "record_id",
                    "created_at",
                    "subject_id",
                )
            )
        )

    async def request(self, subject: UUID, request_id: UUID) -> ClaimResult | None:
        row = (
            (
                await self._work.session.execute(
                    sa.select(data_claim_requests).where(
                        data_claim_requests.c.subject_id == subject,
                        data_claim_requests.c.request_id == request_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else self._value(row)

    async def get(self, subject: UUID, identifier: UUID) -> ClaimResult | None:
        row = (
            (
                await self._work.session.execute(
                    sa.select(data_claim_requests).where(
                        data_claim_requests.c.subject_id == subject,
                        data_claim_requests.c.id == identifier,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else self._value(row)

    async def page(self, subject: UUID, filters: ClaimFilter) -> tuple[list[ClaimResult], int]:
        conditions = [data_claim_requests.c.subject_id == subject]
        if filters.request_id is not None:
            conditions.append(data_claim_requests.c.request_id == filters.request_id)
        if filters.type_id is not None:
            conditions.append(data_claim_requests.c.requested_type_id == filters.type_id)
        selected = (
            sa.select(data_claim_requests)
            .where(*conditions)
            .order_by(data_claim_requests.c.created_at.desc(), data_claim_requests.c.id.desc())
            .offset((filters.page - 1) * filters.page_size)
            .limit(filters.page_size)
            .subquery()
        )
        total = (
            sa.select(sa.func.count().label("total"))
            .select_from(data_claim_requests)
            .where(*conditions)
            .subquery()
        )
        rows = (
            (
                await self._work.session.execute(
                    sa.select(selected, total.c.total)
                    .select_from(total.outerjoin(selected, sa.true()))
                    .order_by(selected.c.created_at.desc(), selected.c.id.desc())
                )
            )
            .mappings()
            .all()
        )
        return [self._value(row) for row in rows if row["id"] is not None], int(rows[0]["total"])

    async def type_exists(self, type_id: UUID) -> bool:
        return await SqlDataTypeRepository(self._work).get(type_id) is not None

    async def access(self, actor: DataActor, type_id: UUID) -> AccessContext:
        return await SqlStateRepository(self._work).access(actor, type_id)

    async def take(self, type_id: UUID, order: Order, repeat: bool, now: datetime) -> UUID | None:
        """Pick and hand out one record in this transaction (status/counters updated)."""
        session = self._work.session
        record_id = await session.scalar(candidate_query(type_id, order, repeat))
        if record_id is None:
            return None
        state = data_record_states
        values: dict[str, object] = {
            "claim_count": state.c.claim_count + 1,
            "last_claimed_at": now,
            "updated_at": now,
        }
        if not repeat:
            values["status"] = "used"
        result = await session.execute(
            state.update()
            .where(state.c.record_id == record_id, state.c.status == "unused")
            .values(**values)
        )
        # The row is locked; losing the status guard would mean it was changed by this very
        # statement's snapshot -- report "nothing handed out" rather than double-allocating.
        return record_id if cast(CursorResult[Any], result).rowcount == 1 else None

    async def set_status(
        self,
        record_id: UUID,
        target: Status,
        allowed_from: frozenset[Status] | None,
        actor_id: UUID,
        now: datetime,
        subject: UUID | None,
    ) -> StatusChange | None:
        return await SqlStateRepository(self._work).set_status(
            record_id, target, allowed_from, actor_id, now, subject
        )

    async def create(self, value: ClaimResult) -> None:
        await self._work.session.execute(
            data_claim_requests.insert().values(
                id=value.id,
                subject_id=value.subject_id,
                request_id=value.request_id,
                requested_type_id=value.type_id,
                outcome=value.outcome,
                record_id=value.record_id,
                created_at=value.created_at,
            )
        )

    async def source(self, record_id: UUID) -> RecordCandidate | None:
        return await SqlQueryRepository(self._work).encrypted(record_id, None)

    async def audit(
        self, actor: DataActor, value: ClaimResult, action: str, request_id: str, principal: str
    ) -> None:
        await self._work.session.execute(
            security_audit_events.insert().values(
                id=uuid4(),
                actor_id=actor.user_id,
                actor_type=principal,
                action=action,
                target_id=value.id,
                outcome="success",
                occurred_at=datetime.now(UTC),
                request_id=request_id,
                details={"outcome": value.outcome},
            )
        )


class SqlClaimWork(SqlAlchemyUnitOfWork):
    @property
    def claims(self) -> SqlClaimRepository:
        return SqlClaimRepository(self)


@asynccontextmanager
async def claim_work(sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[SqlClaimWork]:
    try:
        async with SqlClaimWork(sessions) as work:
            yield work
    except DBAPIError as error:
        # Classify only after rollback and close, including failures raised at commit.
        if getattr(error.orig, "sqlstate", None) in {"40P01", "40001"}:
            raise ClaimTransactionAborted() from None
        if (
            isinstance(error, IntegrityError)
            and unique_constraint(error) == "uq_data_claim_requests_subject_request"
        ):
            raise ClaimRequestRace() from None
        raise
