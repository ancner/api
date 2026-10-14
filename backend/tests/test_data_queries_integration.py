"""Real query isolation, immutable ciphertext, read auditing and credential changes."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from test_data_foundation import keys
from test_data_records_integration import activate, peer_actor
from test_data_records_integration import record_service as record_service
from test_data_types_integration import type_case as type_case
from test_session_integration import session_case as session_case

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_queries import RecordFilter, RecordQueryService
from api_platform.application.data_records import DataConflict, RecordService
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import (
    IdentityNotFound,
    IdentityReauthenticationRequired,
)
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer, decode_payload
from api_platform.infrastructure.data_keys import register_bindings
from api_platform.infrastructure.data_queries import SqlQueryRepository, SqlQueryWork
from api_platform.infrastructure.data_records import SqlRecordWork
from api_platform.infrastructure.data_schema import data_records
from api_platform.infrastructure.identity_schema import (
    auth_sessions,
    roles,
    security_audit_events,
    users,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def queries(type_case):
    _, _, case = type_case
    return RecordQueryService(
        lambda: SqlQueryWork(case["factory"]),
        AeadDataProtector(keys(), JcsCanonicalizer()),
        decode_payload,
    )


async def read_audits(engine):
    async with engine.connect() as connection:
        return (
            (
                await connection.execute(
                    sa.select(security_audit_events).where(
                        security_audit_events.c.action == "data.payload.read"
                    )
                )
            )
            .mappings()
            .all()
        )


async def test_sql_owner_scope_counts_filters_and_metadata_do_not_read_ciphertext(
    type_case, record_service, queries, identity_engine
):
    _, actor, _ = type_case
    value = await activate(type_case)
    own = await record_service.submit(actor, value.id, uuid4(), {"secret": "own"}, "request")
    peer = await peer_actor(identity_engine)
    other = await record_service.submit(
        peer, value.id, own.submission_id, {"secret": "peer"}, "request"
    )
    assert await queries.page(peer, RecordFilter()) == ([other], 1)
    assert await queries.page(actor, RecordFilter(submission_id=own.submission_id)) == ([own], 1)
    assert await queries.page(actor, RecordFilter(owner_id=peer.user_id)) == ([other], 1)
    assert await queries.page(actor, RecordFilter(page=3, page_size=1)) == ([], 2)
    assert await queries.page(actor, RecordFilter(type_id=uuid4())) == ([], 0)
    assert await queries.page(
        actor, RecordFilter(created_from=own.created_at, created_to=other.created_at)
    ) == ([own], 1)
    first, total = await queries.page(actor, RecordFilter(page_size=1))
    assert first == [own] and total == 2
    with pytest.raises(IdentityNotFound):
        await queries.get(peer, own.id)
    assert await queries.get(actor, other.id) == other
    # Metadata remains independently readable even when ciphertext authentication fails.
    async with identity_engine.begin() as connection:
        await connection.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == peer.credential_id)
            .values(reauthenticated_at=datetime.now(UTC))
        )
        await connection.execute(
            data_records.update().where(data_records.c.id == other.id).values(ciphertext=bytes(16))
        )
    assert await queries.get(peer, other.id) == other
    with pytest.raises(DataUnavailableError):
        await queries.payload(peer, other.id, "request")
    assert await read_audits(identity_engine) == []


async def test_paused_reads_and_superadmin_foreign_payload_audit_actual_actor(
    type_case, record_service, queries, identity_engine
):
    types, actor, case = type_case
    value = await activate(type_case)
    peer = await peer_actor(identity_engine)
    meta = await record_service.submit(peer, value.id, uuid4(), {"secret": "peer"}, "request")
    await types.status(actor, value.id, value.revision, "paused", "request")
    assert await queries.payload(actor, meta.id, "original") == {"secret": "peer"}
    audit = (await read_audits(identity_engine))[0]
    assert audit["actor_id"] == actor.user_id and audit["target_id"] == meta.id
    assert audit["request_id"] == "original" and audit["details"] == {}
    async with case["factory"]() as session, session.begin():
        admin = await session.scalar(sa.select(roles.c.id).where(roles.c.code == "admin"))
        await session.execute(
            users.update().where(users.c.id == actor.user_id).values(role_id=admin)
        )
    assert await queries.get(actor, meta.id) == meta
    with pytest.raises(IdentityNotFound):
        await queries.payload(actor, meta.id, "denied")
    assert len(await read_audits(identity_engine)) == 1


async def test_original_audit_failure_rolls_back_and_does_not_deliver(
    type_case, record_service, queries, identity_engine
):
    _, actor, _ = type_case
    value = await activate(type_case)
    meta = await record_service.submit(actor, value.id, uuid4(), {"secret": "own"}, "request")
    original = SqlQueryRepository.audit

    async def failed(self, *args):
        await original(self, *args)
        raise RuntimeError("synthetic post-audit failure")

    with patch.object(SqlQueryRepository, "audit", failed):
        with pytest.raises(RuntimeError):
            await queries.payload(actor, meta.id, "request")
    assert await read_audits(identity_engine) == []
    assert await queries.payload(actor, meta.id, "request") == {"secret": "own"}
    assert len(await read_audits(identity_engine)) == 1


async def test_original_holds_shared_credential_lock_until_audit_commit(
    type_case, record_service, queries, identity_engine
):
    _, actor, _ = type_case
    value = await activate(type_case)
    meta = await record_service.submit(actor, value.id, uuid4(), {"secret": "own"}, "request")
    entered, release = asyncio.Event(), asyncio.Event()
    original = SqlQueryRepository.audit

    async def waiting(self, *args):
        entered.set()
        await asyncio.wait_for(release.wait(), 10)
        await original(self, *args)

    with patch.object(SqlQueryRepository, "audit", waiting):
        task = asyncio.create_task(queries.payload(actor, meta.id, "request"))
        try:
            await asyncio.wait_for(entered.wait(), 10)
            with pytest.raises(DBAPIError) as error:
                async with identity_engine.begin() as connection:
                    await connection.execute(sa.text("SET LOCAL lock_timeout = '100ms'"))
                    await connection.execute(
                        auth_sessions.update()
                        .where(auth_sessions.c.id == actor.credential_id)
                        .values(revoked_at=datetime.now(UTC), revocation_reason="logout")
                    )
            assert getattr(error.value.orig, "sqlstate", None) == "55P03"
        finally:
            release.set()
            result = await asyncio.wait_for(task, 10)
        assert result == {"secret": "own"}
    async with identity_engine.begin() as connection:
        await connection.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == actor.credential_id)
            .values(revoked_at=datetime.now(UTC), revocation_reason="logout")
        )
    with pytest.raises(AuthenticationFailed):
        await queries.payload(actor, meta.id, "denied")
    assert len(await read_audits(identity_engine)) == 1


@pytest.mark.parametrize("change", ["disabled", "role", "reauth"])
async def test_current_authority_after_decryption_is_required(
    type_case, record_service, identity_engine, change
):
    _, actor, case = type_case
    value = await activate(type_case)
    peer = await peer_actor(identity_engine)
    meta = await record_service.submit(peer, value.id, uuid4(), {"secret": "peer"}, "request")
    calls = 0

    class ChangingWork(SqlQueryWork):
        async def __aenter__(self):
            nonlocal calls
            calls += 1
            if calls == 2:
                async with identity_engine.begin() as connection:
                    if change == "disabled":
                        await connection.execute(
                            users.update()
                            .where(users.c.id == actor.user_id)
                            .values(status="disabled")
                        )
                    elif change == "role":
                        admin = await connection.scalar(
                            sa.select(roles.c.id).where(roles.c.code == "admin")
                        )
                        await connection.execute(
                            users.update().where(users.c.id == actor.user_id).values(role_id=admin)
                        )
                    else:
                        await connection.execute(
                            auth_sessions.update()
                            .where(auth_sessions.c.id == actor.credential_id)
                            .values(reauthenticated_at=datetime.now(UTC) - timedelta(minutes=6))
                        )
            return await super().__aenter__()

    service = RecordQueryService(
        lambda: ChangingWork(case["factory"]),
        AeadDataProtector(keys(), JcsCanonicalizer()),
        decode_payload,
    )
    error = {
        "disabled": AuthenticationFailed,
        "role": IdentityNotFound,
        "reauth": IdentityReauthenticationRequired,
    }[change]
    with pytest.raises(error):
        await service.payload(actor, meta.id, "request")
    assert await read_audits(identity_engine) == []


async def test_encryption_rotation_keeps_old_reads_and_type_fingerprint(
    type_case, record_service, identity_engine
):
    _, actor, case = type_case
    value = await activate(type_case)
    first = await record_service.submit(actor, value.id, uuid4(), {"secret": "old"}, "request")
    original = keys()
    rotated = replace(
        original,
        encryption={**original.encryption, "e2": bytes(range(64, 96))},
        active_encryption_id="e2",
    )
    async with case["factory"]() as session, session.begin():
        await register_bindings(session, rotated)
    protector = AeadDataProtector(rotated, JcsCanonicalizer())
    writes = RecordService(lambda: SqlRecordWork(case["factory"]), protector, JcsCanonicalizer())
    second = await writes.submit(actor, value.id, uuid4(), {"secret": "new"}, "request")
    reads = RecordQueryService(lambda: SqlQueryWork(case["factory"]), protector, decode_payload)
    assert await reads.payload(actor, first.id, "request") == {"secret": "old"}
    assert await reads.payload(actor, second.id, "request") == {"secret": "new"}
    with pytest.raises(DataConflict) as error:
        await writes.submit(actor, value.id, uuid4(), {"secret": "old"}, "request")
    assert error.value.code == "DATA_DUPLICATE"
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(
                sa.select(data_records.c.encryption_key_id).where(data_records.c.id == second.id)
            )
            == "e2"
        )
