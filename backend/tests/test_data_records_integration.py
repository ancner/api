"""Real PostgreSQL rejection races, ciphertext integrity and atomic audit rollback."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from test_data_foundation import keys
from test_data_types_integration import type_case as type_case
from test_identity_migrations import add_user
from test_session_integration import session_case as session_case

from api_platform.application.data_crypto import (
    DataUnavailableError,
    EncryptedPayload,
    PayloadContext,
)
from api_platform.application.data_records import DataConflict, RecordMetadata, RecordService
from api_platform.application.data_types import DataActor
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.bootstrap.data_operations import available
from api_platform.domain.data_rules import DataPolicy, ProjectionRule
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer
from api_platform.infrastructure.data_records import SqlRecordRepository, SqlRecordWork
from api_platform.infrastructure.data_schema import data_records, data_types
from api_platform.infrastructure.identity_schema import auth_sessions, security_audit_events, users

pytestmark = pytest.mark.integration


async def test_real_deadlock_rolls_back_losing_record_and_audit_without_replay(
    type_case, record_service, identity_engine
):
    _, actor, _ = type_case
    types = [await activate(type_case), await activate(type_case)]
    submissions = {value.id: uuid4() for value in types}
    other = {types[0].id: types[1].id, types[1].id: types[0].id}
    entered = set()
    ready = asyncio.Event()
    original = SqlRecordRepository.audit

    async def crossed_lock(self, metadata, principal, request_id):
        # Both real writes and audits exist provisionally before fault injection.
        # Production never takes this reversed extra lock; only this disposable test does.
        await original(self, metadata, principal, request_id)
        assert metadata.type_id not in entered  # No automatic service replay.
        entered.add(metadata.type_id)
        if len(entered) == 2:
            ready.set()
        await asyncio.wait_for(ready.wait(), 5)
        await self._work.session.execute(
            sa.select(data_types.c.id)
            .where(data_types.c.id == other[metadata.type_id])
            .with_for_update()
        )

    with patch.object(SqlRecordRepository, "audit", crossed_lock):
        results = await asyncio.wait_for(
            asyncio.gather(
                *(
                    available(
                        record_service.submit(
                            actor, value.id, submissions[value.id], {"account": "deadlock"}, "race"
                        )
                    )
                    for value in types
                ),
                return_exceptions=True,
            ),
            8,
        )
    winners = [result for result in results if isinstance(result, RecordMetadata)]
    failures = [result for result in results if isinstance(result, DataUnavailableError)]
    assert len(winners) == len(failures) == 1
    # PostgreSQL chooses the victim; the test must not depend on task scheduling.
    original_error = failures[0].__context__
    assert getattr(getattr(original_error, "orig", None), "sqlstate", None) == "40P01"
    assert str(failures[0]) == "Data protection unavailable"
    assert len(entered) == 2
    async with identity_engine.connect() as connection:
        assert (await connection.scalars(sa.select(data_records.c.id))).all() == [winners[0].id]
        audits = (
            await connection.execute(
                sa.select(security_audit_events.c.target_id, security_audit_events.c.outcome).where(
                    security_audit_events.c.action == "data.submit"
                )
            )
        ).all()
        assert audits == [(winners[0].id, "success")]
    # Explicit caller recovery with the original submission ID succeeds only after rollback.
    loser = next(value for value in types if value.id != winners[0].type_id)
    recovered = await record_service.submit(
        actor, loser.id, submissions[loser.id], {"account": "deadlock"}, "recovery"
    )
    assert recovered.submission_id == submissions[loser.id]
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 2
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "data.submit")
            )
            == 2
        )


@pytest.fixture
def record_service(type_case):
    _, _, case = type_case
    return RecordService(
        lambda: SqlRecordWork(case["factory"]),
        AeadDataProtector(keys(), JcsCanonicalizer()),
        JcsCanonicalizer(),
    )


async def activate(type_case, policy=None):
    policy = policy or DataPolicy("content", "owner")
    types, actor, _ = type_case
    draft = await types.create(actor, "data_" + uuid4().hex, "Data fixture", policy, "request")
    return await types.status(actor, draft.id, 1, "active", "request")


async def peer_actor(engine):
    user = await add_user(engine)
    now, sid = datetime.now(UTC), uuid4()
    async with engine.begin() as connection:
        await connection.execute(
            auth_sessions.insert().values(
                id=sid,
                user_id=user["id"],
                auth_epoch=1,
                csrf_nonce=uuid4().bytes + uuid4().bytes,
                created_at=now,
                last_refreshed_at=now,
                idle_expires_at=now + timedelta(hours=1),
                absolute_expires_at=now + timedelta(days=1),
            )
        )
    return DataActor(user["id"], sid, access_expires_at=now + timedelta(minutes=10))


async def test_encrypted_payload_projection_and_exact_audit(
    type_case, record_service, identity_engine
):
    _, actor, _ = type_case
    value = await activate(
        type_case,
        DataPolicy(
            "fields",
            "owner",
            ("/account",),
            projections=(ProjectionRule("region", "/region", True),),
        ),
    )
    payload = {"account": "synthetic", "password": "synthetic-sensitive", "region": "west"}
    meta = await record_service.submit(actor, value.id, uuid4(), payload, "request")
    assert meta.projection == {"region": "west"}
    async with identity_engine.connect() as connection:
        row = (await connection.execute(sa.select(data_records))).mappings().one()
        assert row["owner_id"] == actor.user_id
        assert row["ciphertext"] != JcsCanonicalizer().encode(payload)
        context = PayloadContext(
            row["id"],
            value.id,
            actor.user_id,
            row["fingerprint"],
            row["encryption_key_id"],
            value.dedup_key_id,
        )
        protector = AeadDataProtector(keys(), JcsCanonicalizer())
        assert protector.decrypt(
            EncryptedPayload(row["nonce"], row["ciphertext"]), context
        ) == JcsCanonicalizer().encode(payload)
        events = (
            (
                await connection.execute(
                    sa.select(security_audit_events).where(
                        security_audit_events.c.action == "data.submit"
                    )
                )
            )
            .mappings()
            .all()
        )
        assert len(events) == 1 and events[0]["target_id"] == meta.id and events[0]["details"] == {}
    with pytest.raises(DataConflict) as error:
        await record_service.submit(
            actor, value.id, uuid4(), {**payload, "password": "different"}, "request"
        )
    assert error.value.code == "DATA_DUPLICATE"


@pytest.mark.parametrize("same_submission", [False, True])
async def test_eight_concurrent_requests_commit_one_record_and_one_audit(
    type_case, record_service, identity_engine, same_submission
):
    _, actor, _ = type_case
    value = await activate(type_case)
    submission = uuid4()
    results = await asyncio.gather(
        *(
            record_service.submit(
                actor,
                value.id,
                submission if same_submission else uuid4(),
                {"account": "same"},
                "request",
            )
            for _ in range(8)
        ),
        return_exceptions=True,
    )
    winners = [result for result in results if not isinstance(result, Exception)]
    conflicts = [result for result in results if isinstance(result, DataConflict)]
    assert len(winners) == 1 and len(conflicts) == 7
    assert {error.code for error in conflicts} == {
        "DATA_SUBMISSION_CONFLICT" if same_submission else "DATA_DUPLICATE"
    }
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 1
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "data.submit")
            )
            == 1
        )


@pytest.mark.parametrize("scope", ["owner", "type"])
async def test_owner_or_type_scope_and_global_owner_submission(
    type_case, record_service, identity_engine, scope
):
    _, actor, _ = type_case
    value = await activate(type_case, DataPolicy("content", scope))
    submission = uuid4()
    await record_service.submit(actor, value.id, submission, {"account": "same"}, "request")
    peer = await peer_actor(identity_engine)
    if scope == "type":
        with pytest.raises(DataConflict) as error:
            await record_service.submit(peer, value.id, submission, {"account": "same"}, "request")
        assert error.value.code == "DATA_DUPLICATE"
    else:
        assert (
            await record_service.submit(peer, value.id, submission, {"account": "same"}, "request")
        ).owner_id == peer.user_id
    other = await activate(type_case)
    with pytest.raises(DataConflict) as error:
        await record_service.submit(actor, other.id, submission, {"account": "other"}, "request")
    assert error.value.code == "DATA_SUBMISSION_CONFLICT"


async def test_nonce_collision_reencrypts_and_unrecognized_errors_are_not_duplicates(
    type_case, record_service, identity_engine
):
    _, actor, _ = type_case
    value = await activate(type_case)
    await record_service.submit(actor, value.id, uuid4(), {"account": "first"}, "request")
    async with identity_engine.connect() as connection:
        nonce = await connection.scalar(sa.select(data_records.c.nonce))
    fresh = uuid4().bytes[:12]
    with patch(
        "api_platform.infrastructure.data_crypto.secrets.token_bytes", side_effect=[nonce, fresh]
    ) as random:
        await record_service.submit(actor, value.id, uuid4(), {"account": "second"}, "request")
    assert random.call_count == 2
    with patch("api_platform.infrastructure.data_crypto.secrets.token_bytes", return_value=nonce):
        with pytest.raises(DataUnavailableError):
            await record_service.submit(actor, value.id, uuid4(), {"account": "third"}, "request")
    # Primary UUID collision is deliberately not one of the classified business constraints.
    async with identity_engine.connect() as connection:
        existing = await connection.scalar(sa.select(data_records.c.id).limit(1))
    with patch("api_platform.application.data_records.uuid4", return_value=existing):
        with pytest.raises(IntegrityError):
            await record_service.submit(actor, value.id, uuid4(), {"account": "fourth"}, "request")
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 2


async def test_audit_failure_rolls_back_record(type_case, record_service, identity_engine):
    _, actor, _ = type_case
    value = await activate(type_case)
    with patch.object(
        SqlRecordRepository, "audit", AsyncMock(side_effect=RuntimeError("synthetic audit failure"))
    ):
        with pytest.raises(RuntimeError):
            await record_service.submit(actor, value.id, uuid4(), {}, "request")
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 0


@pytest.mark.parametrize("change", ["disabled", "epoch", "paused"])
async def test_real_state_change_after_snapshot_prevents_commit(type_case, identity_engine, change):
    types, actor, case = type_case
    value = await activate(type_case)
    calls = 0

    class ChangingWork(SqlRecordWork):
        async def __aenter__(self):
            nonlocal calls
            calls += 1
            if calls == 2:
                if change == "paused":
                    await types.status(actor, value.id, value.revision, "paused", "request")
                else:
                    async with identity_engine.begin() as connection:
                        await connection.execute(
                            users.update()
                            .where(users.c.id == actor.user_id)
                            .values(
                                **(
                                    {"status": "disabled"}
                                    if change == "disabled"
                                    else {"auth_epoch": 2}
                                )
                            )
                        )
            return await super().__aenter__()

    service = RecordService(
        lambda: ChangingWork(case["factory"]),
        AeadDataProtector(keys(), JcsCanonicalizer()),
        JcsCanonicalizer(),
    )
    with pytest.raises(DataConflict if change == "paused" else AuthenticationFailed):
        await service.submit(actor, value.id, uuid4(), {"account": "a"}, "request")
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 0
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "data.submit")
            )
            == 0
        )
