"""Explicit registration and read-only startup validation of immutable key bindings."""

import hmac
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.infrastructure.data_crypto import KeyRing
from api_platform.infrastructure.data_schema import data_key_bindings, data_records, data_types


async def validate_bindings(session: AsyncSession, keys: KeyRing) -> None:
    try:
        rows = (await session.execute(sa.select(data_key_bindings))).mappings().all()
        bindings = {(row["purpose"], row["key_id"]): row["verification_digest"] for row in rows}
        for purpose, values in (("encryption", keys.encryption), ("dedup", keys.dedup)):
            for key_id in values:
                stored = bindings.get((purpose, key_id))
                if stored is None or not hmac.compare_digest(
                    stored, keys.binding_digest(purpose, key_id)
                ):
                    raise DataUnavailableError()
        historical_encryption = (
            (await session.execute(sa.select(data_records.c.encryption_key_id).distinct()))
            .scalars()
            .all()
        )
        historical_dedup = (
            (
                await session.execute(
                    sa.select(data_types.c.dedup_key_id)
                    .where(data_types.c.dedup_key_id.is_not(None))
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        if not set(historical_encryption) <= set(keys.encryption) or not set(
            historical_dedup
        ) <= set(keys.dedup):
            raise DataUnavailableError()
    except SQLAlchemyError:
        raise DataUnavailableError() from None


async def register_bindings(session: AsyncSession, keys: KeyRing) -> None:
    """Caller owns a single transaction. This routine never changes existing rows."""
    try:
        for purpose, values in (("encryption", keys.encryption), ("dedup", keys.dedup)):
            for key_id in sorted(values):
                await session.execute(
                    insert(data_key_bindings)
                    .values(
                        purpose=purpose,
                        key_id=key_id,
                        verification_digest=keys.binding_digest(purpose, key_id),
                        registered_at=datetime.now(UTC),
                    )
                    .on_conflict_do_nothing()
                )
        await validate_bindings(session, keys)
    except SQLAlchemyError:
        raise DataUnavailableError() from None
