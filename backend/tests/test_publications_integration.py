"""Real encrypted sources, independent transactions and publication SQL invariants."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
import sqlalchemy as sa
from test_data_foundation import keys
from test_data_records_integration import activate, peer_actor
from test_data_records_integration import record_service as record_service
from test_data_types_integration import type_case as type_case
from test_session_integration import session_case as session_case

from api_platform.application.data_publications import (
    PublicationConflict,
    PublicationFilter,
    PublicationService,
)
from api_platform.application.identity_tokens import IdentityForbidden
from api_platform.domain.data_rules import DataPolicy
from api_platform.infrastructure.claim_schema import data_claim_requests, data_publications
from api_platform.infrastructure.data_crypto import AeadDataProtector, KeyRing
from api_platform.infrastructure.data_json import JcsCanonicalizer, decode_payload
from api_platform.infrastructure.data_publications import (
    SqlPublicationRepository,
    SqlPublicationWork,
)
from api_platform.infrastructure.identity_schema import roles, security_audit_events, users

pytestmark = pytest.mark.integration


@pytest.fixture
def publications(type_case):
    return PublicationService(
        lambda: SqlPublicationWork(type_case[2]["factory"]),
        AeadDataProtector(keys(), JcsCanonicalizer()),
        decode_payload,
    )


@pytest.mark.parametrize("mode", ["fields", "content"])
async def test_cross_owner_business_identity_race_and_permanent_representative(
    identity_engine, type_case, record_service, publications, mode
):
    _, actor, _ = type_case
    policy = DataPolicy(mode, "owner", ("/account",) if mode == "fields" else ())
    kind = await activate(type_case, policy)
    sources = []
    for index in range(8):
        peer = await peer_actor(identity_engine)
        sources.append(
            await record_service.submit(
                peer,
                kind.id,
                uuid4(),
                {"account": "same", "secret": str(index) if mode == "fields" else "same"},
                "source",
            )
        )

    async def publish(source):
        try:
            return await publications.set_status(actor, source.id, 0, "published", "publish")
        except PublicationConflict as error:
            assert error.code == "DATA_PUBLICATION_DUPLICATE"
            return None

    results = await asyncio.gather(*(publish(source) for source in sources))
    winners = [value for value in results if value is not None]
    assert len(winners) == 1
    winner = winners[0][0]
    withdrawn, _ = await publications.set_status(
        actor, winner.record_id, 1, "withdrawn", "withdraw"
    )
    assert withdrawn.revision == 2
    assert (
        await publish(next(source for source in sources if source.id != winner.record_id)) is None
    )
    republished, _ = await publications.set_status(
        actor, winner.record_id, 2, "published", "republish"
    )
    assert republished.revision == 3 and republished.created_at == winner.created_at
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(data_publications)) == 1
        )
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action.like("data.publish.%"))
            )
            == 3
        )
    page, total = await publications.page(actor, PublicationFilter(type_id=kind.id))
    assert total == 1 and page == [republished]
    assert await publications.page(actor, PublicationFilter(page=2)) == ([], 1)


async def test_same_source_concurrent_publish_revision_and_allocated_withdrawal(
    identity_engine, type_case, record_service, publications
):
    _, actor, _ = type_case
    kind = await activate(type_case)
    source = await record_service.submit(actor, kind.id, uuid4(), {"account": "one"}, "source")

    async def publish():
        try:
            return await publications.set_status(actor, source.id, 0, "published", "race")
        except PublicationConflict as error:
            assert error.code == "DATA_PUBLICATION_CONFLICT"
            return None

    results = await asyncio.gather(*(publish() for _ in range(8)))
    assert sum(result is not None for result in results) == 1
    first = await publications.get(actor, source.id)
    assert await publications.set_status(actor, source.id, 1, "published", "noop") == (first, False)
    async with identity_engine.begin() as connection:
        await connection.execute(
            data_claim_requests.insert().values(
                id=uuid4(),
                subject_id=actor.user_id,
                request_id=uuid4(),
                requested_type_id=kind.id,
                record_id=source.id,
                outcome="allocated",
                created_at=first.created_at,
            )
        )
    with pytest.raises(PublicationConflict) as error:
        await publications.set_status(actor, source.id, 1, "withdrawn", "withdraw")
    assert error.value.code == "DATA_ALREADY_ALLOCATED"
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action.like("data.publish.%"))
            )
            == 1
        )


@pytest.mark.parametrize("failure", ["audit", "commit"])
@pytest.mark.parametrize("operation", ["create", "withdraw"])
async def test_publish_and_audit_rollback(
    identity_engine, type_case, record_service, publications, failure, operation
):
    _, actor, _ = type_case
    kind = await activate(type_case)
    source = await record_service.submit(actor, kind.id, uuid4(), {"account": "one"}, "source")
    if operation == "withdraw":
        await publications.set_status(actor, source.id, 0, "published", "first")
    owner = SqlPublicationRepository if failure == "audit" else SqlPublicationWork
    with patch.object(owner, failure, AsyncMock(side_effect=RuntimeError("fixture"))):
        with pytest.raises(RuntimeError):
            await publications.set_status(
                actor,
                source.id,
                0 if operation == "create" else 1,
                "published" if operation == "create" else "withdrawn",
                "request",
            )
    async with identity_engine.connect() as connection:
        assert await connection.scalar(
            sa.select(sa.func.count()).select_from(data_publications)
        ) == (0 if operation == "create" else 1)
        assert await connection.scalar(
            sa.select(sa.func.count())
            .select_from(security_audit_events)
            .where(security_audit_events.c.action.like("data.publish.%"))
        ) == (0 if operation == "create" else 1)
    if operation == "withdraw":
        current = await publications.get(actor, source.id)
        assert current.status == "published" and current.revision == 1


async def test_paused_type_rotation_and_distinct_types_preserve_identity(
    type_case, record_service, publications
):
    types, actor, case = type_case
    first, second = await activate(type_case), await activate(type_case)
    source = await record_service.submit(actor, first.id, uuid4(), {"account": "one"}, "source")
    other = await record_service.submit(actor, second.id, uuid4(), {"account": "one"}, "source")
    await types.status(actor, first.id, first.revision, "paused", "pause")
    published, _ = await publications.set_status(actor, source.id, 0, "published", "first")
    distinct, _ = await publications.set_status(actor, other.id, 0, "published", "second")
    assert published.fingerprint != distinct.fingerprint
    await publications.set_status(actor, source.id, 1, "withdrawn", "withdraw")
    ring = KeyRing(
        dict(keys().encryption) | {"e2": b"e" * 32},
        dict(keys().dedup) | {"d2": b"d" * 32},
        "e2",
        "d2",
    )
    rotated = PublicationService(
        lambda: SqlPublicationWork(case["factory"]),
        AeadDataProtector(ring, JcsCanonicalizer()),
        decode_payload,
    )
    restored, _ = await rotated.set_status(actor, source.id, 2, "published", "restore")
    assert restored.fingerprint == published.fingerprint


async def test_role_demotion_during_lock_free_decrypt_prevents_publication(
    identity_engine, type_case, record_service, publications
):
    _, actor, _ = type_case
    kind = await activate(type_case)
    source = await record_service.submit(actor, kind.id, uuid4(), {"account": "one"}, "source")
    # Inject the real state change between snapshot and revalidation, before opening the next UoW.
    original_factory = publications._factory
    calls = 0

    @asynccontextmanager
    async def factory():
        nonlocal calls
        calls += 1
        if calls == 2:
            async with identity_engine.begin() as connection:
                role = await connection.scalar(sa.select(roles.c.id).where(roles.c.code == "admin"))
                await connection.execute(
                    users.update().where(users.c.id == actor.user_id).values(role_id=role)
                )
        async with original_factory() as work:
            yield work

    publications._factory = factory
    with pytest.raises(IdentityForbidden):
        await publications.set_status(actor, source.id, 0, "published", "request")
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(data_publications)) == 0
        )
