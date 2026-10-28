"""Real PostgreSQL migration, cross-owner identity and request constraints."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from identity_support import migrate
from sqlalchemy.exc import IntegrityError
from test_data_persistence import candidate, setup_type
from test_identity_migrations import add_user

from api_platform.domain.claim_rules import CLAIM_ACTIONS
from api_platform.infrastructure.claim_schema import data_claim_requests, data_publications
from api_platform.infrastructure.data_records import unique_constraint
from api_platform.infrastructure.data_schema import data_records
from api_platform.infrastructure.identity_schema import (
    api_token_permissions,
    api_tokens,
    permissions,
    role_permissions,
    roles,
    security_audit_events,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def publication_case(identity_engine):
    context = await setup_type(identity_engine)
    record = candidate(context)
    now = datetime.now(UTC)
    async with identity_engine.begin() as connection:
        await connection.execute(data_records.insert().values(**record))
    return (
        context,
        record,
        dict(
            record_id=record["id"],
            type_id=context["type_id"],
            distribution_fingerprint=bytes(32),
            identity_version="claim-jcs-1",
            status="published",
            revision=1,
            creator_id=context["owner_id"],
            last_actor_id=context["owner_id"],
            created_at=now,
            updated_at=now,
            withdrawn_at=None,
        ),
    )


async def test_claim_permission_matrix_and_empty_feature_roundtrip(
    identity_engine, publication_case
):
    async with identity_engine.begin() as connection:
        grants = (
            await connection.execute(
                sa.select(roles.c.code, permissions.c.code, permissions.c.machine_allowed)
                .select_from(roles.join(role_permissions).join(permissions))
                .where(permissions.c.code.in_(CLAIM_ACTIONS))
            )
        ).all()
        assert {(role, action) for role, action, _ in grants} == {
            (role, action)
            for role in ("super_admin", "admin", "user", "api_user")
            for action in CLAIM_ACTIONS
            if role == "super_admin" or action != "data.publish.manage"
        }
        assert len(grants) == 13
        assert all(machine == (action != "data.publish.manage") for _, action, machine in grants)
        await connection.run_sync(
            lambda sync: migrate(sync, "0002_data_foundation", downgrade=True)
        )
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 1
        assert await connection.scalar(sa.select(sa.func.count()).select_from(permissions)) == 18
        await connection.run_sync(lambda sync: migrate(sync, "head"))
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"distribution_fingerprint": bytes(31)},
        {"identity_version": "other"},
        {"revision": 0},
        {"revision": None},
        {"status": "other"},
        {"status": "withdrawn"},
        {"withdrawn_at": datetime.now(UTC)},
        {"updated_at": datetime(2000, 1, 1, tzinfo=UTC)},
        {"type_id": uuid4()},
        {"creator_id": uuid4()},
    ],
)
async def test_publication_checks_and_composite_relationships(
    identity_engine, publication_case, changes
):
    _, _, publication = publication_case
    with pytest.raises(IntegrityError):
        async with identity_engine.begin() as connection:
            await connection.execute(data_publications.insert().values(**(publication | changes)))


async def test_publication_fingerprint_is_permanent_and_races_commit_once(
    identity_engine, publication_case
):
    context, _, publication = publication_case
    sources = []
    async with identity_engine.begin() as connection:
        for index in range(8):
            source = candidate(context)
            source["owner_id"] = (await add_user(identity_engine))["id"]
            source["fingerprint"] = bytes([index + 1]) * 32
            await connection.execute(data_records.insert().values(**source))
            sources.append(source)

    async def publish(source):
        try:
            async with identity_engine.begin() as connection:
                await connection.execute(
                    data_publications.insert().values(**(publication | {"record_id": source["id"]}))
                )
            return source["id"]
        except IntegrityError as error:
            assert unique_constraint(error) == "uq_data_publications_identity"
            return None

    results = await asyncio.gather(*(publish(source) for source in sources))
    winners = [result for result in results if result is not None]
    assert len(winners) == 1
    async with identity_engine.begin() as connection:
        now = datetime.now(UTC)
        await connection.execute(
            data_publications.update()
            .where(data_publications.c.record_id == winners[0])
            .values(status="withdrawn", revision=2, updated_at=now, withdrawn_at=now)
        )
    assert await publish(next(source for source in sources if source["id"] != winners[0])) is None
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(data_publications)) == 1
        )


def request(context, *, record_id=None, outcome="no_candidate", request_id=None):
    return dict(
        id=uuid4(),
        subject_id=context["owner_id"],
        request_id=request_id or uuid4(),
        requested_type_id=context["type_id"],
        record_id=record_id,
        outcome=outcome,
        created_at=datetime.now(UTC),
    )


@pytest.mark.parametrize("change", ["allocated_null", "empty_record", "other_type", "outcome"])
async def test_request_outcome_and_composite_type_checks(identity_engine, publication_case, change):
    context, record, publication = publication_case
    other = await setup_type(identity_engine)
    async with identity_engine.begin() as connection:
        await connection.execute(data_publications.insert().values(**publication))
    values = request(context, record_id=record["id"], outcome="allocated")
    values.update(
        {
            "allocated_null": {"record_id": None},
            "empty_record": {"outcome": "no_candidate"},
            "other_type": {"requested_type_id": other["type_id"]},
            "outcome": {"outcome": "pending"},
        }[change]
    )
    with pytest.raises(IntegrityError):
        async with identity_engine.begin() as connection:
            await connection.execute(data_claim_requests.insert().values(**values))


SUPERSEDED = (
    "Superseded by ADR-042: claims now come from record status (no publish step, repeat "
    "claims per model); see test_status_claims_integration.py."
)


@pytest.mark.skip(reason=SUPERSEDED)
async def test_permanent_record_request_identity_and_nullable_empty_results(
    identity_engine, publication_case
):
    context, record, publication = publication_case
    async with identity_engine.begin() as connection:
        await connection.execute(data_publications.insert().values(**publication))
        for _ in range(3):
            await connection.execute(data_claim_requests.insert().values(**request(context)))

    async def allocate():
        try:
            async with identity_engine.begin() as connection:
                await connection.execute(
                    data_claim_requests.insert().values(
                        **request(context, record_id=record["id"], outcome="allocated")
                    )
                )
            return True
        except IntegrityError as error:
            assert unique_constraint(error) == "uq_data_claim_requests_record"
            return False

    assert sum(await asyncio.gather(*(allocate() for _ in range(8)))) == 1
    values = request(context)
    async with identity_engine.begin() as connection:
        await connection.execute(data_claim_requests.insert().values(**values))
    with pytest.raises(IntegrityError) as error:
        async with identity_engine.begin() as connection:
            await connection.execute(
                data_claim_requests.insert().values(**(values | {"id": uuid4()}))
            )
    assert unique_constraint(error.value) == "uq_data_claim_requests_subject_request"
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(data_claim_requests))
            == 5
        )


@pytest.mark.parametrize("usage", ["publication", "empty_request", "scope", "audit"])
async def test_claim_downgrade_refuses_any_feature_fact(identity_engine, publication_case, usage):
    context, record, publication = publication_case
    async with identity_engine.begin() as connection:
        if usage == "publication":
            await connection.execute(data_publications.insert().values(**publication))
        elif usage == "empty_request":
            await connection.execute(data_claim_requests.insert().values(**request(context)))
        elif usage == "audit":
            await connection.execute(
                security_audit_events.insert().values(
                    id=uuid4(),
                    actor_id=context["owner_id"],
                    actor_type="human",
                    action="data.claim.allocate",
                    target_id=record["id"],
                    outcome="success",
                    occurred_at=datetime.now(UTC),
                    request_id="test",
                    details={},
                )
            )
        else:
            now, token = datetime.now(UTC), uuid4()
            await connection.execute(
                api_tokens.insert().values(
                    id=token,
                    user_id=context["owner_id"],
                    name="Test scope",
                    secret_digest=uuid4().bytes + uuid4().bytes,
                    created_at=now,
                    expires_at=now + timedelta(days=1),
                    created_by=context["owner_id"],
                )
            )
            permission = await connection.scalar(
                sa.select(permissions.c.id).where(permissions.c.code == "data.claim")
            )
            await connection.execute(
                api_token_permissions.insert().values(token_id=token, permission_id=permission)
            )
    with pytest.raises(RuntimeError, match="unused feature"):
        async with identity_engine.begin() as connection:
            await connection.run_sync(
                lambda sync: migrate(sync, "0002_data_foundation", downgrade=True)
            )
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(permissions)
                .where(permissions.c.code.in_(CLAIM_ACTIONS))
            )
            == 4
        )
