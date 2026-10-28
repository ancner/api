"""Permanent request semantics, strict retry classification, secret delivery and cancellation."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from test_data_queries import case as query_case

from api_platform.application.data_claims import (
    ClaimFilter,
    ClaimRequestConflict,
    ClaimRequestRace,
    ClaimResult,
    ClaimService,
    ClaimTransactionAborted,
)
from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_states import member_context
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import IdentityForbidden, IdentityNotFound
from api_platform.domain.data_rules import DataValidationError
from api_platform.infrastructure.data_json import decode_payload

GRANTS = {"data.claim", "data.claim.read", "data.claim.payload.read"}


def case(*, token=False, role="user", grants=None):
    _, actor, original, _, _, meta = query_case(role, token, grants or GRANTS)
    repo = SimpleNamespace(
        identity=original.identity,
        request=AsyncMock(return_value=None),
        get=AsyncMock(return_value=None),
        page=AsyncMock(return_value=([], 0)),
        type_exists=AsyncMock(return_value=True),
        take=AsyncMock(return_value=meta.id),
        access=AsyncMock(return_value=member_context(meta.type_id)),
        create=AsyncMock(),
        audit=AsyncMock(),
        source=original.encrypted,
    )
    work = SimpleNamespace(claims=repo, commit=AsyncMock())
    state = dict(inside=False, entered=0, closed=0)

    @asynccontextmanager
    async def factory():
        state["entered"] += 1
        state["inside"] = True
        try:
            yield work
        finally:
            state["inside"] = False
            state["closed"] += 1

    def decrypt(*_):
        assert not state["inside"]
        return b'{"secret":"synthetic-only"}'

    protector = Mock(decrypt=Mock(side_effect=decrypt))
    return (
        ClaimService(factory, protector, decode_payload),
        actor,
        repo,
        work,
        protector,
        meta,
        state,
    )


def result(actor, meta, outcome="allocated", request_id=None):
    return ClaimResult(
        uuid4(),
        request_id or uuid4(),
        meta.type_id,
        outcome,
        meta.id if outcome == "allocated" else None,
        datetime.now(UTC),
        actor.user_id,
    )


@pytest.mark.parametrize("candidate", [True, False])
async def test_terminal_created_once_and_same_key_replay_never_allocates_again(candidate):
    service, actor, repo, work, _, meta, _ = case()
    if not candidate:
        repo.take.return_value = None
    key = uuid4()
    value, created = await service.allocate(actor, meta.type_id, key, "request")
    assert created and value.request_id == key and value.subject_id == actor.user_id
    assert value.outcome == ("allocated" if candidate else "no_candidate")
    repo.request.return_value = value
    assert await service.allocate(actor, meta.type_id, key, "request") == (value, False)
    repo.take.assert_awaited_once()
    repo.create.assert_awaited_once()
    repo.audit.assert_awaited_once()
    work.commit.assert_awaited_once()
    with pytest.raises(ClaimRequestConflict):
        await service.allocate(actor, uuid4(), key, "request")
    repo.create.assert_awaited_once()


async def test_named_request_race_rolls_back_then_only_recovers_current_subject():
    service, actor, repo, work, _, meta, state = case()
    saved = result(actor, meta)
    repo.request.side_effect = [None, saved]
    repo.create.side_effect = ClaimRequestRace()
    assert await service.allocate(actor, meta.type_id, saved.request_id, "request") == (
        saved,
        False,
    )
    assert state["entered"] == state["closed"] == 2
    repo.take.assert_awaited_once()
    repo.audit.assert_not_awaited()
    work.commit.assert_not_awaited()
    assert all(call.args[0] == actor.user_id for call in repo.request.await_args_list)


@pytest.mark.parametrize("saved", ["missing", "wrong_type"])
async def test_named_race_cannot_silently_pick_another_candidate(saved):
    service, actor, repo, _, _, meta, _ = case()
    value = None if saved == "missing" else replace(result(actor, meta), type_id=uuid4())
    repo.request.side_effect = [None, value]
    repo.create.side_effect = ClaimRequestRace()
    with pytest.raises(DataUnavailableError if saved == "missing" else ClaimRequestConflict):
        await service.allocate(actor, meta.type_id, uuid4(), "request")
    repo.take.assert_awaited_once()


@pytest.mark.parametrize("at", ["create", "commit"])
async def test_only_known_aborted_transactions_retry_entire_unit_with_original_key(at):
    service, actor, repo, work, _, meta, state = case()
    target = getattr(repo if at == "create" else work, at)
    target.side_effect = [ClaimTransactionAborted(), ClaimTransactionAborted(), None]
    key = uuid4()
    with patch(
        "api_platform.application.data_claims.asyncio.sleep", new_callable=AsyncMock
    ) as sleep:
        value, _ = await service.allocate(actor, meta.type_id, key, "request")
    assert value.request_id == key and state["closed"] == state["entered"] == 3
    assert [call.args[0] for call in sleep.await_args_list] == [0.025, 0.05]
    assert all(call.args == (actor.user_id, key) for call in repo.request.await_args_list)


async def test_retry_limit_and_reauthentication_on_every_attempt():
    service, actor, repo, work, _, meta, state = case()
    repo.create.side_effect = ClaimTransactionAborted()
    with patch("api_platform.application.data_claims.asyncio.sleep", new_callable=AsyncMock):
        with pytest.raises(DataUnavailableError):
            await service.allocate(actor, meta.type_id, uuid4(), "request")
    assert state["entered"] == state["closed"] == 3
    repo.identity.assert_awaited()
    work.commit.assert_not_awaited()


async def test_permission_loss_during_backoff_stops_retry_before_another_write():
    service, actor, repo, _, _, meta, state = case()
    repo.create.side_effect = ClaimTransactionAborted()
    user, credential = repo.identity.return_value

    async def lose_permission(_):
        repo.identity.return_value = replace(user, permissions=frozenset()), credential

    with patch("api_platform.application.data_claims.asyncio.sleep", side_effect=lose_permission):
        with pytest.raises(IdentityForbidden):
            await service.allocate(actor, meta.type_id, uuid4(), "request")
    assert state["entered"] == state["closed"] == 2
    repo.create.assert_awaited_once()


@pytest.mark.parametrize(
    "error", [OSError("unknown commit"), RuntimeError("audit"), asyncio.CancelledError()]
)
async def test_unknown_or_cancelled_writes_never_retry(error):
    service, actor, repo, work, _, meta, state = case()
    work.commit.side_effect = error
    with pytest.raises(type(error)):
        await service.allocate(actor, meta.type_id, uuid4(), "request")
    assert state["entered"] == state["closed"] == 1
    repo.create.assert_awaited_once()


async def test_five_second_attempt_budget_cleans_up_without_replay(monkeypatch):
    service, actor, repo, _, _, meta, state = case()
    original = asyncio.timeout

    def bounded(seconds):
        assert seconds == 5
        return original(0.01)  # Shorten only this test's clock, preserving production argument.

    monkeypatch.setattr("api_platform.application.data_claims.asyncio.timeout", bounded)

    async def blocked(*_):
        await asyncio.Event().wait()

    repo.create.side_effect = blocked
    with pytest.raises(DataUnavailableError):
        await service.allocate(actor, meta.type_id, uuid4(), "request")
    assert state["entered"] == state["closed"] == 1
    repo.create.assert_awaited_once()


@pytest.mark.parametrize("token", [False, True])
@pytest.mark.parametrize("action", sorted(GRANTS))
async def test_each_action_is_independent_for_humans_and_api_tokens(token, action):
    service, actor, repo, _, _, meta, _ = case(token=token, grants={"profile.read"})
    operation = (
        service.allocate(actor, meta.type_id, uuid4(), "request")
        if action == "data.claim"
        else service.get(actor, uuid4())
        if action == "data.claim.read"
        else service.payload(actor, uuid4(), "request")
    )
    with pytest.raises(IdentityForbidden):
        await operation
    repo.create.assert_not_awaited()
    repo.source.assert_not_awaited()


async def test_payload_needs_no_p4_owner_permission_but_rechecks_before_audit():
    service, actor, repo, work, protector, meta, _ = case()
    claim = result(actor, meta)
    repo.get.return_value = claim
    assert await service.payload(actor, claim.id, "request") == {"secret": "synthetic-only"}
    work.commit.assert_awaited_once()
    user, credential = repo.identity.return_value

    def revoke(*_):
        repo.identity.return_value = (
            user,
            replace(credential, state=replace(credential.state, revoked_at=datetime.now(UTC))),
        )
        return b'{"secret":"synthetic-only"}'

    protector.decrypt.side_effect = revoke
    with pytest.raises(AuthenticationFailed):
        await service.payload(actor, claim.id, "request")
    repo.audit.assert_awaited_once()


@pytest.mark.parametrize("failure", ["empty", "foreign", "changed", "audit", "commit", "reauth"])
async def test_original_never_delivered_without_current_immutable_authority_and_committed_audit(
    failure,
):
    service, actor, repo, work, protector, meta, _ = case()
    claim = result(actor, meta)
    repo.get.return_value = claim
    if failure in {"empty", "foreign"}:
        repo.get.return_value = (
            replace(claim, outcome="no_candidate", record_id=None) if failure == "empty" else None
        )
    elif failure == "changed":
        repo.get.side_effect = [claim, replace(claim, record_id=uuid4())]
    elif failure in {"audit", "commit"}:
        getattr(repo if failure == "audit" else work, failure).side_effect = RuntimeError("fixture")
    else:
        user, credential = repo.identity.return_value
        repo.identity.return_value = (
            user,
            replace(credential, reauthenticated_at=datetime.now(UTC) - timedelta(minutes=6)),
        )
    with pytest.raises((IdentityNotFound, DataUnavailableError, RuntimeError, IdentityForbidden)):
        await service.payload(actor, claim.id, "request")
    if failure in {"empty", "foreign", "reauth"}:
        protector.decrypt.assert_not_called()


@pytest.mark.parametrize(
    "value", [ClaimFilter(page=0), ClaimFilter(page_size=101), ClaimFilter(page=True)]
)
def test_claim_history_is_bounded(value):
    with pytest.raises(DataValidationError):
        value.validate()
