"""Ingestion orchestration with real normalization/encryption and transaction barriers."""

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from test_data_foundation import keys
from test_data_types import identity

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_records import DataConflict, RecordService
from api_platform.application.data_states import member_context
from api_platform.application.data_types import DataPolicyChanged, DataType, authorize
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import IdentityForbidden
from api_platform.domain.data_rules import DataPolicy, DataValidationError
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer


def case(results=("inserted",), scope="owner"):
    user, credential, actor = identity()
    user = replace(user, role="user", permissions=frozenset({"data.submit"}))
    now = datetime.now(UTC)
    value = DataType(
        uuid4(),
        "accounts",
        "Accounts",
        "active",
        2,
        DataPolicy("content", scope),
        actor.user_id,
        now,
        now,
        now,
        "d1",
    )
    repo = SimpleNamespace(
        identity=AsyncMock(return_value=(user, credential)),
        type=AsyncMock(return_value=value),
        insert=AsyncMock(side_effect=results),
        next_sequence=AsyncMock(return_value=1),
        audit=AsyncMock(),
        access=AsyncMock(return_value=member_context(value.id)),
    )
    entered = {"count": 0, "inside": False}
    work = SimpleNamespace(records=repo, commit=AsyncMock())

    @asynccontextmanager
    async def factory():
        entered["count"] += 1
        entered["inside"] = True
        try:
            yield work
        finally:
            entered["inside"] = False

    real = AeadDataProtector(keys(), JcsCanonicalizer())

    class Protector:
        active_encryption_key_id = "e1"

        def fingerprint(self, *args):
            assert not entered["inside"]
            return real.fingerprint(*args)

        def encrypt(self, *args):
            assert not entered["inside"]
            return real.encrypt(*args)

    service = RecordService(factory, Protector(), JcsCanonicalizer())
    return service, actor, value, repo, work, entered, real


async def test_submit_only_permission_encrypts_outside_locks_and_commits_after_audit():
    service, actor, value, repo, work, entered, real = case()
    payload = {"password": "synthetic-sensitive-value"}
    submission = uuid4()
    meta = await service.submit(actor, value.id, submission, payload, "request")
    candidate = repo.insert.call_args.args[0]
    assert (
        real.decrypt(candidate.encrypted, candidate.context)
        == b'{"password":"synthetic-sensitive-value"}'
    )
    assert meta.owner_id == actor.user_id and meta.submission_id == submission
    assert meta.projection == {}
    assert "synthetic" not in repr(candidate)
    assert entered["count"] == 2
    repo.audit.assert_awaited_once_with(meta, "human", "request")
    work.commit.assert_awaited_once()


@pytest.mark.parametrize(
    "result,code", [("duplicate", "DATA_DUPLICATE"), ("submission", "DATA_SUBMISSION_CONFLICT")]
)
async def test_conflicts_do_not_audit_or_commit(result, code):
    service, actor, value, repo, work, _, _ = case((result,))
    with pytest.raises(DataConflict) as failure:
        await service.submit(actor, value.id, uuid4(), {}, "request")
    assert failure.value.code == code
    repo.audit.assert_not_awaited()
    work.commit.assert_not_awaited()


async def test_nonce_retries_are_outside_locks_bounded_and_audit_once():
    service, actor, value, repo, work, entered, _ = case(("nonce", "nonce", "inserted"))
    await service.submit(actor, value.id, uuid4(), {}, "request")
    candidates = [call.args[0] for call in repo.insert.call_args_list]
    assert len({value.encrypted.nonce for value in candidates}) == 3
    assert len({value.metadata.id for value in candidates}) == 1
    assert entered["count"] == 4
    repo.audit.assert_awaited_once()
    work.commit.assert_awaited_once()
    service, actor, value, repo, work, _, _ = case(("nonce",) * 3)
    with pytest.raises(DataUnavailableError):
        await service.submit(actor, value.id, uuid4(), {}, "request")
    assert repo.insert.await_count == 3
    work.commit.assert_not_awaited()


@pytest.mark.parametrize("change", ["paused", "revision", "revoked"])
async def test_state_changes_during_crypto_fail_closed(change):
    service, actor, value, repo, work, _, _ = case()
    changed = replace(value, status="paused") if change == "paused" else replace(value, revision=3)
    repo.type.side_effect = [value, changed if change != "revoked" else value]
    if change == "revoked":
        user, credential = repo.identity.return_value
        repo.identity.side_effect = [
            (user, credential),
            (replace(user, state=replace(user.state, status="disabled")), credential),
        ]
    expected = {
        "paused": DataConflict,
        "revision": DataPolicyChanged,
        "revoked": AuthenticationFailed,
    }[change]
    with pytest.raises(expected):
        await service.submit(actor, value.id, uuid4(), {}, "request")
    repo.insert.assert_not_awaited()
    work.commit.assert_not_awaited()


async def test_normalized_expansion_respects_existing_ciphertext_bound():
    service, actor, value, repo, work, _, _ = case()
    with pytest.raises(DataValidationError):
        await service.submit(actor, value.id, uuid4(), {"numbers": [0.000001] * 8000}, "request")
    repo.insert.assert_not_awaited()


async def test_manage_flag_cannot_be_weakened_by_action_override():
    user, credential, actor = identity()
    with pytest.raises(IdentityForbidden):
        await authorize(
            Mock(identity=AsyncMock(return_value=(user, credential))),
            actor,
            manage=True,
            action="data.submit",
        )


@pytest.mark.parametrize(
    "payload", [{"n": 1e30}, {"n": float("nan")}, {"text": "\x00"}, {"text": "\ud800"}]
)
async def test_direct_service_calls_cannot_bypass_json_domain_limits(payload):
    service, actor, value, repo, work, _, _ = case()
    with pytest.raises(DataValidationError):
        await service.submit(actor, value.id, uuid4(), payload, "request")
    repo.insert.assert_not_awaited()
    work.commit.assert_not_awaited()
