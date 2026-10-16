"""Scope, bounded windows, exact counts and post-query credential revalidation."""

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_data_queries import case

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_statistics import (
    MAX_COUNT,
    StatisticFilter,
    StatisticService,
    StatisticSnapshot,
)
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import (
    IdentityForbidden,
    IdentityReauthenticationRequired,
)
from api_platform.domain.data_rules import DataValidationError
from api_platform.infrastructure.data_statistics import statistic_query

NOW = datetime.now(UTC)
WINDOW = StatisticFilter(NOW - timedelta(days=7), NOW)


def stats_case(role="user", token=False, grants=None):
    _, actor, original, _, _, _ = case(
        role, token, grants or {"data.read", "data.claim.read", "data.publish.manage"}
    )
    repo = SimpleNamespace(
        identity=original.identity,
        aggregate=AsyncMock(return_value=StatisticSnapshot(NOW, {"total": 0})),
    )
    work = SimpleNamespace(statistics=repo, commit=AsyncMock())

    @asynccontextmanager
    async def factory():
        yield work

    return StatisticService(factory), actor, repo, work


@pytest.mark.parametrize(
    "role,token,all_visible",
    [
        ("user", False, False),
        ("admin", False, True),
        ("super_admin", False, True),
        ("super_admin", True, False),
        ("api_user", True, False),
    ],
)
async def test_records_exact_scope_and_optional_owner(role, token, all_visible):
    service, actor, repo, work = stats_case(role, token)
    value, scope = await service.query(actor, "records", WINDOW)
    assert scope == ("all" if all_visible else "self")
    assert value.counts == {"total": 0}
    assert repo.aggregate.await_args.args[2] == (None if all_visible else actor.user_id)
    owner = uuid4()
    if all_visible:
        assert (await service.query(actor, "records", replace(WINDOW, owner_id=owner)))[1] == "self"
        assert repo.aggregate.await_args.args[1].owner_id == owner
    else:
        with pytest.raises(IdentityForbidden):
            await service.query(actor, "records", replace(WINDOW, owner_id=owner))
    work.commit.assert_not_awaited()


@pytest.mark.parametrize(
    "token,role", [(False, "user"), (False, "super_admin"), (True, "api_user")]
)
async def test_claims_never_bypass_subject(token, role):
    service, actor, repo, _ = stats_case(role, token)
    repo.aggregate.return_value = StatisticSnapshot(NOW, dict(total=2, allocated=1, no_candidate=1))
    assert (await service.query(actor, "claims", WINDOW))[1] == "self"
    assert repo.aggregate.await_args.args[2] == actor.user_id
    with pytest.raises(DataValidationError):
        await service.query(actor, "claims", replace(WINDOW, owner_id=uuid4()))
    with pytest.raises(DataUnavailableError):
        statistic_query("claims", WINDOW, None)


@pytest.mark.parametrize("role,token", [("user", False), ("admin", False), ("super_admin", True)])
async def test_publications_reject_non_superadmin_human(role, token):
    service, actor, repo, _ = stats_case(role, token)
    with pytest.raises(IdentityForbidden):
        await service.query(actor, "publications", WINDOW)
    repo.aggregate.assert_not_awaited()


async def test_publications_require_recent_proof_and_independent_manage_permission():
    service, actor, repo, _ = stats_case("super_admin")
    user, credential = repo.identity.return_value
    repo.identity.return_value = user, replace(credential, reauthenticated_at=None)
    with pytest.raises(IdentityReauthenticationRequired):
        await service.query(actor, "publications", WINDOW)
    repo.aggregate.assert_not_awaited()
    repo.identity.return_value = user, replace(credential, reauthenticated_at=NOW)
    repo.aggregate.return_value = StatisticSnapshot(NOW, dict(total=2, published=1, withdrawn=1))
    assert (await service.query(actor, "publications", WINDOW))[1] == "all"
    user = replace(user, permissions=frozenset({"data.payload.read"}))
    repo.identity.return_value = user, credential
    with pytest.raises(IdentityForbidden):
        await service.query(actor, "publications", WINDOW)


@pytest.mark.parametrize(
    "kind,grants",
    [
        ("records", {"data.payload.read"}),
        ("claims", {"data.claim"}),
        ("claims", {"data.claim.payload.read"}),
    ],
)
async def test_missing_exact_read_scope_is_denied(kind, grants):
    service, actor, repo, _ = stats_case(token=True, grants=grants)
    with pytest.raises(IdentityForbidden):
        await service.query(actor, kind, WINDOW)
    repo.aggregate.assert_not_awaited()


async def test_post_query_revocation_never_delivers_counts():
    service, actor, repo, work = stats_case()
    user, credential = repo.identity.return_value
    repo.identity.side_effect = [(user, credential), (user, None)]
    with pytest.raises(AuthenticationFailed):
        await service.query(actor, "records", WINDOW)
    repo.aggregate.assert_awaited_once()
    work.commit.assert_not_awaited()


@pytest.mark.parametrize(
    "filters",
    [
        replace(WINDOW, created_to=WINDOW.created_from),
        replace(WINDOW, created_to=WINDOW.created_from - timedelta(seconds=1)),
        replace(WINDOW, created_to=WINDOW.created_from + timedelta(days=31, microseconds=1)),
        replace(WINDOW, created_from=NOW.replace(tzinfo=None)),
        replace(WINDOW, type_id="invalid"),
    ],
)
async def test_invalid_windows_fail_before_repository(filters):
    service, actor, repo, _ = stats_case()
    with pytest.raises(DataValidationError):
        await service.query(actor, "records", filters)
    repo.identity.assert_not_awaited()


def test_31_days_is_allowed_and_query_never_selects_sensitive_columns_or_locks():
    filters = replace(WINDOW, created_to=WINDOW.created_from + timedelta(days=31))
    filters.validate("records")
    for kind in ("records", "claims", "publications"):
        text = str(statistic_query(kind, filters, uuid4() if kind == "claims" else None)).lower()
        assert "statement_timestamp" in text
        assert not any(
            value in text
            for value in (
                "ciphertext",
                "fingerprint",
                "projection",
                "for update",
                "for share",
                " join ",
            )
        )


@pytest.mark.parametrize(
    "counts", [{"total": -1}, {"total": True}, {"total": MAX_COUNT + 1}, {"total": 1, "secret": 0}]
)
async def test_invalid_repository_counts_fail_closed(counts):
    service, actor, repo, _ = stats_case()
    repo.aggregate.return_value = StatisticSnapshot(NOW, counts)
    with pytest.raises(DataUnavailableError):
        await service.query(actor, "records", WINDOW)


@pytest.mark.parametrize(
    "kind,counts",
    [
        ("publications", dict(total=3, published=1, withdrawn=1)),
        ("claims", dict(total=3, allocated=1, no_candidate=1)),
    ],
)
async def test_inconsistent_counts_are_not_delivered(kind, counts):
    service, actor, repo, _ = stats_case("super_admin")
    repo.aggregate.return_value = StatisticSnapshot(NOW, counts)
    with pytest.raises(DataUnavailableError):
        await service.query(actor, kind, WINDOW)
