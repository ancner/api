"""Explicit task-key registration; startup validation is read-only."""

import hmac
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from api_platform.domain.task_rules import TaskUnavailableError
from api_platform.infrastructure.data_schema import data_key_bindings
from api_platform.infrastructure.task_crypto import TaskKeyRing
from api_platform.infrastructure.task_schema import device_task_payloads


async def validate_task_bindings(session: AsyncSession, keys: TaskKeyRing) -> None:
    try:
        rows = (await session.execute(sa.select(data_key_bindings))).mappings().all()
        bindings = {(row["purpose"], row["key_id"]): row["verification_digest"] for row in rows}
        for key_id in keys.keys:
            stored = bindings.get(("task_encryption", key_id))
            if stored is None or not hmac.compare_digest(stored, keys.binding_digest(key_id)):
                raise TaskUnavailableError()
        historical = (
            (await session.execute(sa.select(device_task_payloads.c.key_id).distinct()))
            .scalars()
            .all()
        )
        if not set(historical) <= set(keys.keys):
            raise TaskUnavailableError()
    except SQLAlchemyError:
        raise TaskUnavailableError() from None


async def register_task_bindings(session: AsyncSession, keys: TaskKeyRing) -> None:
    """Caller owns the transaction. A material alias never overwrites another binding."""
    try:
        for key_id in sorted(keys.keys):
            await session.execute(
                insert(data_key_bindings)
                .values(
                    purpose="task_encryption",
                    key_id=key_id,
                    verification_digest=keys.binding_digest(key_id),
                    registered_at=datetime.now(UTC),
                )
                .on_conflict_do_nothing()
            )
        await validate_task_bindings(session, keys)
    except SQLAlchemyError:
        raise TaskUnavailableError() from None
