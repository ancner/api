"""Abrupt process exit, conflicting publication transitions and real deadline cleanup."""

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
import sqlalchemy as sa
from test_claims_integration import claims as claims
from test_claims_integration import seed
from test_data_records_integration import peer_actor
from test_data_records_integration import record_service as record_service
from test_data_types_integration import type_case as type_case
from test_publications_integration import publications as publications
from test_session_integration import session_case as session_case

from api_platform.application.data_claims import ClaimFilter
from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_publications import PublicationConflict
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.bootstrap.data_operations import available
from api_platform.infrastructure.claim_schema import data_claim_requests, data_publications
from api_platform.infrastructure.data_claims import SqlClaimRepository
from api_platform.infrastructure.data_publications import SqlPublicationRepository
from api_platform.infrastructure.identity_schema import auth_sessions, security_audit_events

SUPERSEDED = (
    "Superseded by ADR-042: claims now come from record status (no publish step, repeat "
    "claims per model); see test_status_claims_integration.py."
)


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skip(reason=SUPERSEDED),
]


@pytest.mark.parametrize("phase", ["before_commit", "after_commit"])
async def test_abrupt_process_exit_is_reconciled_without_duplicate_allocation(
    identity_engine, type_case, record_service, publications, claims, phase
):
    kind, records = await seed(type_case, record_service, publications)
    actor, key = type_case[1], uuid4()
    async with identity_engine.connect() as connection:
        schema = await connection.scalar(sa.text("SELECT current_schema()"))
    context = dict(
        schema=schema,
        user_id=str(actor.user_id),
        credential_id=str(actor.credential_id),
        type_id=str(kind.id),
        request_id=str(key),
        phase=phase,
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(Path(__file__).with_name("_claim_process_worker.py")),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(json.dumps(context).encode()), 15)
        assert process.returncode == 73
        assert output.strip() == ("Claim crash phase: " + phase).encode()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    # Wait for PostgreSQL to finish connection-loss rollback, without polling or sleeps.
    async with identity_engine.begin() as connection:
        await connection.execute(
            sa.select(data_publications.c.record_id)
            .where(data_publications.c.record_id == records[0].id)
            .with_for_update()
        )
    page, total = await claims.page(actor, ClaimFilter(request_id=key))
    assert total == (1 if phase == "after_commit" else 0)
    value, created = await claims.allocate(actor, kind.id, key, "explicit-reconciliation")
    assert created == (phase == "before_commit") and value.record_id == records[0].id
    if page:
        assert value == page[0]
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(data_claim_requests))
            == 1
        )
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "data.claim.allocate")
            )
            == 1
        )


async def test_claim_during_uncommitted_withdrawal_does_not_allocate(
    identity_engine, type_case, record_service, publications, claims
):
    kind, records = await seed(type_case, record_service, publications)
    actor = await peer_actor(identity_engine)
    entered, release = asyncio.Event(), asyncio.Event()
    original = SqlPublicationRepository.audit

    async def pause(repo, *args):
        await original(repo, *args)
        entered.set()
        await release.wait()

    with patch.object(SqlPublicationRepository, "audit", pause):
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(
                publications.set_status(type_case[1], records[0].id, 1, "withdrawn", "withdraw")
            )
            try:
                await asyncio.wait_for(entered.wait(), 3)
                result, _ = await claims.allocate(actor, kind.id, uuid4(), "during-withdraw")
                assert result.outcome == "no_candidate"
            finally:
                release.set()
    assert (await publications.get(type_case[1], records[0].id)).status == "withdrawn"
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(data_claim_requests)
                .where(data_claim_requests.c.outcome == "allocated")
            )
            == 0
        )


async def test_withdrawal_waits_for_claim_commit_then_rejects_reallocation(
    identity_engine, type_case, record_service, publications, claims
):
    kind, records = await seed(type_case, record_service, publications)
    actor = await peer_actor(identity_engine)
    inserted, release, waiting = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_audit, original_get = SqlClaimRepository.audit, SqlPublicationRepository.get

    async def pause(repo, *args):
        await original_audit(repo, *args)
        inserted.set()
        await release.wait()

    async def observe(repo, identifier, *, lock=False):
        if lock:
            waiting.set()
        return await original_get(repo, identifier, lock=lock)

    async def withdraw():
        try:
            return await publications.set_status(
                type_case[1], records[0].id, 1, "withdrawn", "withdraw"
            )
        except PublicationConflict as error:
            return error

    with (
        patch.object(SqlClaimRepository, "audit", pause),
        patch.object(SqlPublicationRepository, "get", observe),
    ):
        async with asyncio.TaskGroup() as tasks:
            allocation = tasks.create_task(claims.allocate(actor, kind.id, uuid4(), "claim"))
            try:
                await asyncio.wait_for(inserted.wait(), 3)
                withdrawal = tasks.create_task(withdraw())
                await asyncio.wait_for(waiting.wait(), 3)
            finally:
                release.set()
    value, _ = allocation.result()
    error = withdrawal.result()
    assert isinstance(error, PublicationConflict) and error.code == "DATA_ALREADY_ALLOCATED"
    assert value.record_id == records[0].id
    current = await publications.get(type_case[1], records[0].id)
    assert current.status == "published" and current.revision == 1
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(data_claim_requests))
            == 1
        )
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "data.claim.allocate")
            )
            == 1
        )


async def test_real_five_second_query_cancellation_rolls_back_and_releases_session(
    identity_engine, type_case, record_service, publications, claims
):
    kind, _ = await seed(type_case, record_service, publications)
    actor, key, calls = type_case[1], uuid4(), 0

    async def slow(repo, _):
        nonlocal calls
        calls += 1
        await repo._work.session.execute(sa.text("SELECT pg_sleep(10)"))
        raise AssertionError("The attempt deadline must cancel the query")

    with patch.object(SqlClaimRepository, "candidate", slow):
        with pytest.raises(DataUnavailableError):
            await available(claims.allocate(actor, kind.id, key, "timeout"))
    assert calls == 1
    assert await claims.page(actor, ClaimFilter(request_id=key)) == ([], 0)
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "data.claim.allocate")
            )
            == 0
        )
    assert (await claims.allocate(actor, kind.id, key, "explicit-new-attempt"))[
        0
    ].outcome == "allocated"


async def test_session_revoked_between_decrypt_and_delivery_preserves_allocation_without_raw_audit(
    identity_engine, type_case, record_service, publications, claims
):
    kind, _ = await seed(type_case, record_service, publications)
    actor = type_case[1]
    value, _ = await claims.allocate(actor, kind.id, uuid4(), "claim")
    original_factory, calls = claims._factory, 0

    @asynccontextmanager
    async def changed():
        nonlocal calls
        calls += 1
        if calls == 2:
            async with identity_engine.begin() as connection:
                await connection.execute(
                    auth_sessions.update()
                    .where(auth_sessions.c.id == actor.credential_id)
                    .values(revoked_at=datetime.now(UTC), revocation_reason="fixture")
                )
        async with original_factory() as work:
            yield work

    claims._factory = changed
    with pytest.raises(AuthenticationFailed):
        await claims.payload(actor, value.id, "raw")
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(data_claim_requests))
            == 1
        )
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "data.claim.payload.read")
            )
            == 0
        )
