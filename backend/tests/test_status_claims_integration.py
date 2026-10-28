"""PostgreSQL: status-based claims keep their invariants under real concurrency (ADR-042).

Mirrors the SQLite scenarios in test_status_claims_sqlite.py but adds row-lock races, which
only a real PostgreSQL can prove: no record is handed out twice (non-repeat mode), claim
counters equal the number of allocations, and nothing is lost.
"""

import asyncio
from uuid import uuid4

import pytest
import sqlalchemy as sa
from test_data_records_integration import activate, peer_actor
from test_data_records_integration import record_service as record_service
from test_data_types_integration import type_case as type_case
from test_session_integration import session_case as session_case

from api_platform.application.data_claims import ClaimService
from api_platform.application.data_states import StateService
from api_platform.domain.data_rules import DataPolicy
from api_platform.infrastructure.claim_schema import data_claim_requests
from api_platform.infrastructure.data_claims import claim_work
from api_platform.infrastructure.data_json import decode_payload
from api_platform.infrastructure.data_states import state_work
from api_platform.infrastructure.status_schema import data_record_states

pytestmark = pytest.mark.integration


@pytest.fixture
def claims(type_case, record_service):
    return ClaimService(
        lambda: claim_work(type_case[2]["factory"]), record_service._protector, decode_payload
    )


@pytest.fixture
def states(type_case):
    return StateService(lambda: state_work(type_case[2]["factory"]))


async def seed(type_case, record_service, count):
    _, actor, _ = type_case
    kind = await activate(type_case, DataPolicy("content", "type"))
    records = [
        await record_service.submit(actor, kind.id, uuid4(), {"n": index}, "seed")
        for index in range(count)
    ]
    return kind, records


async def state_counts(engine, kind):
    async with engine.connect() as connection:
        rows = await connection.execute(
            sa.select(data_record_states.c.status, sa.func.count())
            .where(data_record_states.c.type_id == kind.id)
            .group_by(data_record_states.c.status)
        )
        return dict(rows.all())


async def test_new_records_are_unused_and_concurrent_claims_never_double_allocate(
    identity_engine, type_case, record_service, claims
):
    kind, records = await seed(type_case, record_service, 40)
    assert await state_counts(identity_engine, kind) == {"unused": 40}
    actors = [await peer_actor(identity_engine) for _ in range(20)]
    results = []
    for _ in range(3):
        results += await asyncio.gather(
            *(claims.allocate(actor, kind.id, uuid4(), "race") for actor in actors)
        )
    allocated = [value for value, _ in results if value.outcome == "allocated"]
    ids = [value.record_id for value in allocated]
    assert len(ids) == len(set(ids)), "a record was handed out twice"
    # SKIP LOCKED may conservatively answer "none" for a claimer; drain what is left.
    while len(allocated) < 40:
        final, _ = await claims.allocate(actors[0], kind.id, uuid4(), "drain")
        assert final.outcome == "allocated"
        allocated.append(final)
    assert {value.record_id for value in allocated} == {source.id for source in records}
    assert await state_counts(identity_engine, kind) == {"used": 40}
    empty, _ = await claims.allocate(actors[0], kind.id, uuid4(), "empty")
    assert empty.outcome == "no_candidate"


async def test_repeat_model_counts_every_allocation_and_keeps_status(
    identity_engine, type_case, record_service, claims, states
):
    kind, _ = await seed(type_case, record_service, 3)
    await states.update_settings(type_case[1], kind.id, {"allow_repeat_claim": True}, "rules")
    actors = [await peer_actor(identity_engine) for _ in range(12)]
    results = await asyncio.gather(
        *(claims.allocate(actor, kind.id, uuid4(), "repeat") for actor in actors)
    )
    allocated = sum(value.outcome == "allocated" for value, _ in results)
    assert allocated >= 1
    assert await state_counts(identity_engine, kind) == {"unused": 3}
    async with identity_engine.connect() as connection:
        total = await connection.scalar(
            sa.select(sa.func.sum(data_record_states.c.claim_count)).where(
                data_record_states.c.type_id == kind.id
            )
        )
        recorded = await connection.scalar(
            sa.select(sa.func.count())
            .select_from(data_claim_requests)
            .where(
                data_claim_requests.c.requested_type_id == kind.id,
                data_claim_requests.c.outcome == "allocated",
            )
        )
    assert total == recorded == allocated
    # Sequential claims rotate: the next three claims hit three different records.
    sequential = [
        (await claims.allocate(actors[0], kind.id, uuid4(), "seq"))[0].record_id for _ in range(3)
    ]
    assert len(set(sequential)) == 3


async def test_order_override_and_status_transitions(
    identity_engine, type_case, record_service, claims, states
):
    kind, records = await seed(type_case, record_service, 3)
    actor = await peer_actor(identity_engine)
    newest, _ = await claims.allocate(actor, kind.id, uuid4(), "lifo", "lifo")
    assert newest.record_id == records[-1].id
    oldest, _ = await claims.allocate(actor, kind.id, uuid4(), "fifo")
    assert oldest.record_id == records[0].id
    done = await claims.report(actor, oldest.id, "succeeded", "report")
    assert (done.previous, done.current) == ("used", "succeeded")
    back = await claims.report(actor, newest.id, "released", "report")
    assert back.current == "unused"
    await states.set_status(type_case[1], records[1].id, "disabled", "admin")
    again, _ = await claims.allocate(actor, kind.id, uuid4(), "again")
    assert again.record_id == records[-1].id  # the released one; the disabled one is skipped
    assert await state_counts(identity_engine, kind) == {
        "succeeded": 1,
        "used": 1,
        "disabled": 1,
    }
