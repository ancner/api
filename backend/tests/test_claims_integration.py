"""PostgreSQL allocation conservation, row locks, terminal races and unknown commits."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from test_data_records_integration import activate, peer_actor
from test_data_records_integration import record_service as record_service
from test_data_types_integration import type_case as type_case
from test_publications_integration import publications as publications
from test_session_integration import session_case as session_case

from api_platform.application.data_claims import ClaimFilter, ClaimRequestConflict, ClaimService
from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.identity_tokens import IdentityNotFound
from api_platform.bootstrap.data_operations import available
from api_platform.infrastructure.claim_schema import data_claim_requests, data_publications
from api_platform.infrastructure.data_claims import (
    SqlClaimRepository,
    SqlClaimWork,
    candidate_query,
    claim_work,
)
from api_platform.infrastructure.identity_schema import auth_sessions, security_audit_events, users

SUPERSEDED = (
    "Superseded by ADR-042: claims now come from record status (no publish step, repeat "
    "claims per model); see test_status_claims_integration.py."
)


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skip(reason=SUPERSEDED),
]


@pytest.fixture
def claims(type_case, publications):
    return ClaimService(
        lambda: claim_work(type_case[2]["factory"]), publications._protector, publications._decoder
    )


async def seed(type_case, record_service, publications, count=1):
    _, actor, _ = type_case
    kind = await activate(type_case)
    records = []
    for index in range(count):
        source = await record_service.submit(
            actor, kind.id, uuid4(), {"account": str(index)}, "source"
        )
        await publications.set_status(actor, source.id, 0, "published", "publish")
        records.append(source)
    return kind, records


async def test_candidate_plan_uses_only_publication_locks_with_anti_allocation_check(
    identity_engine, type_case, record_service, publications
):
    kind, _ = await seed(type_case, record_service, publications)
    async with identity_engine.connect() as connection:
        query = candidate_query(kind.id).compile(
            dialect=connection.dialect, compile_kwargs={"literal_binds": True}
        )
        assert "FOR UPDATE OF available_publication SKIP LOCKED" in str(query)
        raw = await connection.scalar(sa.text("EXPLAIN (FORMAT JSON) " + str(query)))
        plan = json.loads(raw) if isinstance(raw, str) else raw
    nodes, stack = [], [plan[0]["Plan"]]
    while stack:
        node = stack.pop()
        nodes.append(node)
        stack.extend(node.get("Plans", []))
    assert {"Limit", "LockRows"} <= {node["Node Type"] for node in nodes}
    assert {"data_publications", "data_claim_requests"} <= {
        node.get("Relation Name") for node in nodes
    }
    # Tiny fixture may use sequential scans; this is no large-data index/capacity claim.


async def test_64_identities_32_subjects_conserve_permanent_allocations(
    identity_engine, type_case, record_service, publications, claims
):
    kind, records = await seed(type_case, record_service, publications, 64)
    actors = [await peer_actor(identity_engine) for _ in range(32)]
    results = []
    for _ in range(3):
        results += await asyncio.gather(
            *(claims.allocate(actor, kind.id, uuid4(), "race") for actor in actors)
        )
    allocated = [value for value, _ in results if value.outcome == "allocated"]
    # A skipped/just-committed candidate can conservatively yield no_candidate.
    # Drain any remainder only after all concurrent transactions have exited;
    # correctness does not assume queue fairness or a throughput floor.
    for _ in range(64 - len(allocated)):
        final = await claims.allocate(actors[0], kind.id, uuid4(), "drain")
        assert final[0].outcome == "allocated"
        results.append(final)
        allocated.append(final[0])
    assert len(allocated) == 64 and len({value.record_id for value in allocated}) == 64
    assert {value.record_id for value in allocated} == {source.id for source in records}
    assert sum(value.outcome == "no_candidate" for value, _ in results) == len(results) - 64
    async with identity_engine.connect() as connection:
        assert await connection.scalar(
            sa.select(sa.func.count()).select_from(data_claim_requests)
        ) == len(results)
        assert await connection.scalar(
            sa.select(sa.func.count())
            .select_from(security_audit_events)
            .where(security_audit_events.c.action == "data.claim.allocate")
        ) == len(results)
    value = allocated[0]
    owner = next(actor for actor in actors if actor.user_id == value.subject_id)
    assert (await claims.get(owner, value.id)) == value
    foreign = next(actor for actor in actors if actor.user_id != value.subject_id)
    with pytest.raises(IdentityNotFound):
        await claims.get(foreign, value.id)
    assert await claims.page(foreign, ClaimFilter(request_id=value.request_id)) == ([], 0)


async def test_eight_same_key_requests_commit_one_result_and_one_audit(
    identity_engine, type_case, record_service, publications, claims
):
    kind, _ = await seed(type_case, record_service, publications, 8)
    actor, key = type_case[1], uuid4()
    results = await asyncio.gather(
        *(claims.allocate(actor, kind.id, key, "race") for _ in range(8))
    )
    assert len({value.id for value, _ in results}) == 1
    assert sum(created for _, created in results) == 1
    other = await activate(type_case)
    with pytest.raises(ClaimRequestConflict):
        await claims.allocate(actor, other.id, key, "conflict")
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


async def test_skip_locked_empty_terminal_withdrawal_and_new_request(
    identity_engine, type_case, record_service, publications, claims
):
    kind, records = await seed(type_case, record_service, publications)
    actor, key = type_case[1], uuid4()
    async with identity_engine.begin() as connection:
        await connection.execute(sa.select(data_publications).with_for_update())
        first, created = await claims.allocate(actor, kind.id, key, "locked")
        assert created and first.outcome == "no_candidate"
    assert await claims.allocate(actor, kind.id, key, "replay") == (first, False)
    await publications.set_status(actor, records[0].id, 1, "withdrawn", "withdraw")
    empty, _ = await claims.allocate(actor, kind.id, uuid4(), "withdrawn")
    assert empty.outcome == "no_candidate"
    await publications.set_status(actor, records[0].id, 2, "published", "republish")
    final, _ = await claims.allocate(actor, kind.id, uuid4(), "new")
    assert final.record_id == records[0].id


@pytest.mark.parametrize("failure", ["audit", "before_commit", "after_commit"])
async def test_rollback_and_unknown_commit_only_recover_without_automatic_reissue(
    identity_engine, type_case, record_service, publications, claims, failure
):
    kind, _ = await seed(type_case, record_service, publications)
    actor, key = type_case[1], uuid4()
    original = SqlClaimWork.commit

    async def commit(work):
        if failure == "after_commit":
            await original(work)
        raise OSError("synthetic unknown result")

    owner, name, effect = (
        (SqlClaimRepository, "audit", AsyncMock(side_effect=OSError("fixture")))
        if failure == "audit"
        else (SqlClaimWork, "commit", commit)
    )
    with patch.object(owner, name, effect):
        with pytest.raises(DataUnavailableError):
            await available(claims.allocate(actor, kind.id, key, "unknown"))
    page, total = await claims.page(actor, ClaimFilter(request_id=key))
    assert total == (1 if failure == "after_commit" else 0)
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "data.claim.allocate")
            )
            == total
        )
    if total:
        assert await claims.allocate(actor, kind.id, key, "replay") == (page[0], False)


async def test_cancelled_claim_rolls_back_and_releases_connection(
    identity_engine, type_case, record_service, publications, claims
):
    kind, _ = await seed(type_case, record_service, publications)
    actor, key = type_case[1], uuid4()
    entered = asyncio.Event()
    original = SqlClaimRepository.audit

    async def block(repo, *args):
        await original(repo, *args)
        entered.set()
        await asyncio.Event().wait()

    with patch.object(SqlClaimRepository, "audit", block):
        task = asyncio.create_task(claims.allocate(actor, kind.id, key, "cancel"))
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(data_claim_requests))
            == 0
        )
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "data.claim.allocate")
            )
            == 0
        )
    assert (await claims.allocate(actor, kind.id, key, "new"))[0].outcome == "allocated"


async def test_actual_deadlock_retries_only_loser_and_conserves_final_facts(
    identity_engine, type_case, record_service, publications, claims
):
    kind, records = await seed(type_case, record_service, publications, 2)
    actors = [await peer_actor(identity_engine) for _ in range(2)]
    other = {records[0].id: records[1].id, records[1].id: records[0].id}
    calls, states, ready = {}, [], asyncio.Event()
    original = SqlClaimRepository.audit

    async def crossed(repo, actor, value, *args):
        await original(repo, actor, value, *args)
        calls[actor.user_id] = calls.get(actor.user_id, 0) + 1
        if calls[actor.user_id] != 1:
            return
        if len(calls) == 2:
            ready.set()
        await asyncio.wait_for(ready.wait(), 3)
        try:
            await repo._work.session.execute(
                sa.select(data_publications.c.record_id)
                .where(data_publications.c.record_id == other[value.record_id])
                .with_for_update()
            )
        except DBAPIError as error:
            states.append(error.orig.sqlstate)
            raise

    with patch.object(SqlClaimRepository, "audit", crossed):
        results = await asyncio.gather(
            *(claims.allocate(actor, kind.id, uuid4(), "deadlock") for actor in actors)
        )
    assert states == ["40P01"] and sorted(calls.values()) == [1, 2]
    assert len({value.record_id for value, _ in results}) == 2
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(data_claim_requests))
            == 2
        )
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "data.claim.allocate")
            )
            == 2
        )


async def test_actual_40001_is_classified_after_rollback_then_retried(
    identity_engine, type_case, record_service, publications
):
    kind, records = await seed(type_case, record_service, publications)
    publisher = type_case[1]
    actor = await peer_actor(identity_engine)

    @asynccontextmanager
    async def factory():
        async with claim_work(type_case[2]["factory"]) as work:
            # Only this test uses a stable snapshot to deterministically trigger 40001.
            await work.session.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            yield work

    service = ClaimService(factory, publications._protector, publications._decoder)
    original, states, calls = SqlClaimRepository.candidate, [], 0

    async def changed(repo, type_id):
        nonlocal calls
        calls += 1
        if calls == 1:
            await publications.set_status(publisher, records[0].id, 1, "withdrawn", "withdraw")
            await publications.set_status(publisher, records[0].id, 2, "published", "republish")
        try:
            return await original(repo, type_id)
        except DBAPIError as error:
            states.append(error.orig.sqlstate)
            raise

    with patch.object(SqlClaimRepository, "candidate", changed):
        value, _ = await service.allocate(actor, kind.id, uuid4(), "serialization")
    assert states == ["40001"] and calls == 2 and value.record_id == records[0].id


async def test_permanent_payload_survives_source_owner_disable_and_type_pause(
    identity_engine, type_case, record_service, publications, claims
):
    kind, records = await seed(type_case, record_service, publications)
    actor = await peer_actor(identity_engine)
    value, _ = await claims.allocate(actor, kind.id, uuid4(), "claim")
    # Peer human needs recent reauthentication only for raw delivery.
    async with identity_engine.begin() as connection:
        await connection.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == actor.credential_id)
            .values(reauthenticated_at=datetime.now(UTC))
        )
    await type_case[0].status(type_case[1], kind.id, kind.revision, "paused", "pause")
    async with identity_engine.begin() as connection:
        await connection.execute(
            users.update().where(users.c.id == records[0].owner_id).values(status="disabled")
        )
    assert await claims.payload(actor, value.id, "read") == {"account": "0"}
    assert await claims.get(actor, value.id) == value
