"""PostgreSQL shared identity locks and exclusive type transitions; no commits."""

from datetime import datetime
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_types import DataActor, DataType
from api_platform.application.identity_tokens import StoredToken, TokenSession, TokenUser
from api_platform.domain.data_definition import decode_definition, encode_definition
from api_platform.domain.data_rules import DataValidationError
from api_platform.infrastructure.claim_schema import data_claim_requests, data_publications
from api_platform.infrastructure.data_schema import data_records, data_routes, data_types
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import (
    api_tokens,
    auth_sessions,
    security_audit_events,
    users,
)
from api_platform.infrastructure.identity_tokens import SqlTokenRepository
from api_platform.infrastructure.status_schema import (
    data_access_keys,
    data_record_states,
    data_type_settings,
)


class SqlDataTypeRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work

    async def identity(
        self, actor: DataActor
    ) -> tuple[TokenUser | None, TokenSession | StoredToken | None]:
        session = self._work.session
        # FOR SHARE conflicts with state updates while allowing concurrent data readers/writers.
        await session.execute(
            sa.select(users.c.id).where(users.c.id == actor.user_id).with_for_update(read=True)
        )
        if actor.public:
            return await SqlTokenRepository(session).user(actor.user_id), None
        table = api_tokens if actor.token else auth_sessions
        await session.execute(
            sa.select(table.c.id)
            .where(table.c.id == actor.credential_id)
            .with_for_update(read=True)
        )
        rows = SqlTokenRepository(session)
        user = await rows.user(actor.user_id)
        credential = await (
            rows.token(actor.credential_id) if actor.token else rows.session(actor.credential_id)
        )
        return user, credential

    @staticmethod
    def _value(row: sa.RowMapping) -> DataType:
        try:
            policy = decode_definition(row["definition"])
        except DataValidationError:
            raise DataUnavailableError() from None
        return DataType(
            row["id"],
            row["code"],
            row["name"],
            row["status"],
            row["revision"],
            policy,
            row["creator_id"],
            row["created_at"],
            row["updated_at"],
            row["frozen_at"],
            row["dedup_key_id"],
            row["seq_start"],
            row["next_seq"],
            row["route_id"],
        )

    async def get(self, identifier: UUID, *, exclusive: bool = False) -> DataType | None:
        query = (
            sa.select(data_types)
            .where(data_types.c.id == identifier)
            .with_for_update(read=not exclusive)
        )
        row = (await self._work.session.execute(query)).mappings().one_or_none()
        return None if row is None else self._value(row)

    async def page(self, page: int, size: int) -> tuple[list[DataType], int]:
        # One statement snapshot, including empty/out-of-range pages.
        selected = (
            sa.select(data_types)
            .order_by(data_types.c.created_at, data_types.c.id)
            .offset((page - 1) * size)
            .limit(size)
            .subquery()
        )
        total = sa.select(sa.func.count().label("total")).select_from(data_types).subquery()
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
        return [self._value(row) for row in rows if row["id"] is not None], int(rows[0]["total"])

    async def create(self, value: DataType) -> bool:
        result = await self._work.session.scalar(
            insert(data_types)
            .values(
                id=value.id,
                code=value.code,
                name=value.name,
                status=value.status,
                revision=value.revision,
                definition=encode_definition(value.policy),
                canonical_version="jcs-1",
                dedup_purpose="dedup",
                dedup_key_id=None,
                seq_start=value.seq_start,
                next_seq=value.next_seq,
                route_id=value.route_id,
                creator_id=value.creator_id,
                created_at=value.created_at,
                updated_at=value.updated_at,
                frozen_at=None,
            )
            .on_conflict_do_nothing(index_elements=[data_types.c.code])
            .returning(data_types.c.id)
        )
        return result is not None

    async def update(self, value: DataType, expected: int) -> bool:
        result = await self._work.session.scalar(
            data_types.update()
            .where(data_types.c.id == value.id, data_types.c.revision == expected)
            .values(
                name=value.name,
                status=value.status,
                revision=value.revision,
                definition=encode_definition(value.policy),
                dedup_key_id=value.dedup_key_id,
                frozen_at=value.frozen_at,
                updated_at=value.updated_at,
            )
            .returning(data_types.c.id)
        )
        return result is not None

    async def route_id(self, code: str) -> UUID | None:
        return await self._work.session.scalar(
            sa.select(data_routes.c.id).where(data_routes.c.code == code)
        )

    async def record_count(self, identifier: UUID) -> int:
        return int(
            await self._work.session.scalar(
                sa.select(sa.func.count()).where(data_records.c.type_id == identifier)
            )
            or 0
        )

    async def next_sequence(self, identifier: UUID) -> int:
        """Take the next record number; the row lock serializes submits to one model.

        Runs inside the submit transaction, so a rolled-back submit gives the number back."""
        taken = await self._work.session.scalar(
            data_types.update()
            .where(data_types.c.id == identifier)
            .values(next_seq=data_types.c.next_seq + 1)
            .returning(data_types.c.next_seq)
        )
        if taken is None:
            raise DataUnavailableError()
        return int(taken) - 1

    async def purge(self, identifier: UUID, now: datetime) -> None:
        """Delete the model and everything hanging off it, children first (FKs are RESTRICT)."""
        session = self._work.session
        keys = data_access_keys.c
        # Guest keys die with their model: revoke the tokens, then drop the binding rows.
        token_ids = sa.select(keys.token_id).where(keys.type_id == identifier)
        await session.execute(
            api_tokens.update()
            .where(api_tokens.c.id.in_(token_ids), api_tokens.c.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        for table, column in (
            (data_access_keys, data_access_keys.c.type_id),
            (data_claim_requests, data_claim_requests.c.requested_type_id),
            (data_publications, data_publications.c.type_id),
            (data_record_states, data_record_states.c.type_id),
            (data_records, data_records.c.type_id),
            (data_type_settings, data_type_settings.c.type_id),
            (data_types, data_types.c.id),
        ):
            await session.execute(table.delete().where(column == identifier))

    async def audit(self, actor: DataActor, value: DataType, action: str, request_id: str) -> None:
        await self._work.session.execute(
            security_audit_events.insert().values(
                id=uuid4(),
                actor_id=actor.user_id,
                actor_type="human",
                action=action,
                target_id=value.id,
                outcome="success",
                occurred_at=value.updated_at,
                request_id=request_id,
                details={"revision": value.revision, "status": value.status},
            )
        )


class SqlDataTypeWork(SqlAlchemyUnitOfWork):
    @property
    def types(self) -> SqlDataTypeRepository:
        return SqlDataTypeRepository(self)
