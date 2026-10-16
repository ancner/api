"""Publication authorization, lock-free crypto, snapshot and commit boundaries."""

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from test_data_queries import case as query_case

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_publications import (
    Publication,
    PublicationConflict,
    PublicationFilter,
    PublicationService,
)
from api_platform.application.data_types import DataType
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import (
    IdentityForbidden,
    IdentityReauthenticationRequired,
)
from api_platform.domain.data_rules import DataPolicy, DataValidationError
from api_platform.infrastructure.data_json import decode_payload


def case(role="super_admin", token=False):
    _, actor, original, _, protector, meta = query_case(
        role, token, {"data.publish.manage", "data.payload.read"}
    )
    now = datetime.now(UTC)
    policy = DataType(
        meta.type_id,
        "accounts",
        "Accounts",
        "active",
        2,
        DataPolicy("content", "owner"),
        actor.user_id,
        now,
        now,
        now,
        "d1",
    )
    repo = SimpleNamespace(
        identity=original.identity,
        source=original.encrypted,
        type=AsyncMock(return_value=policy),
        get=AsyncMock(return_value=None),
        create=AsyncMock(),
        update=AsyncMock(),
        audit=AsyncMock(),
        allocated=AsyncMock(return_value=False),
        page=AsyncMock(return_value=([], 0)),
    )
    work = SimpleNamespace(publications=repo, commit=AsyncMock())
    inside = {"value": False}

    @asynccontextmanager
    async def factory():
        inside["value"] = True
        try:
            yield work
        finally:
            inside["value"] = False

    def decrypt(*_):
        assert not inside["value"]
        return b'{"password":"synthetic-sensitive"}'

    protector = Mock(
        decrypt=Mock(side_effect=decrypt), distribution_fingerprint=Mock(return_value=bytes(32))
    )
    return (
        PublicationService(factory, protector, decode_payload),
        actor,
        repo,
        work,
        protector,
        meta,
    )


async def test_first_publish_audit_commit_and_metadata_only():
    service, actor, repo, work, protector, meta = case()
    value, created = await service.set_status(actor, meta.id, 0, "published", "request")
    assert created and value.revision == 1 and value.record_id == meta.id
    repo.create.assert_awaited_once_with(value)
    repo.audit.assert_awaited_once_with(actor, value, "request")
    work.commit.assert_awaited_once()
    protector.distribution_fingerprint.assert_called_once()
    assert "synthetic-sensitive" not in repr(value)


@pytest.mark.parametrize(
    "role,token", [("admin", False), ("user", False), ("api_user", False), ("super_admin", True)]
)
async def test_injected_publish_permission_cannot_bypass_upper_bounds(role, token):
    service, actor, repo, _, protector, meta = case(role, token)
    with pytest.raises(IdentityForbidden):
        await service.set_status(actor, meta.id, 0, "published", "request")
    repo.source.assert_not_awaited()
    protector.decrypt.assert_not_called()


async def test_machine_principal_cannot_publish_even_with_injected_human_session():
    service, actor, repo, _, _, meta = case()
    user, credential = repo.identity.return_value
    repo.identity.return_value = (
        replace(user, state=replace(user.state, principal_type="machine")),
        credential,
    )
    # Existing session validation already rejects machine principals before authorization.
    with pytest.raises(AuthenticationFailed):
        await service.set_status(actor, meta.id, 0, "published", "request")
    repo.source.assert_not_awaited()


@pytest.mark.parametrize("change", ["reauth", "payload", "revoked", "temporary"])
async def test_current_credentials_rechecked_after_crypto(change):
    service, actor, repo, work, protector, meta = case()
    user, credential = repo.identity.return_value

    def decrypt(*_):
        if change == "reauth":
            current = (
                user,
                replace(credential, reauthenticated_at=datetime.now(UTC) - timedelta(minutes=6)),
            )
        elif change == "payload":
            current = (replace(user, permissions=frozenset({"data.publish.manage"})), credential)
        elif change == "revoked":
            current = (
                user,
                replace(credential, state=replace(credential.state, revoked_at=datetime.now(UTC))),
            )
        else:
            current = (
                replace(user, state=replace(user.state, must_change_password=True)),
                credential,
            )
        repo.identity.return_value = current
        return b'{"password":"synthetic-sensitive"}'

    protector.decrypt.side_effect = decrypt
    with pytest.raises((IdentityForbidden, AuthenticationFailed)):
        await service.set_status(actor, meta.id, 0, "published", "request")
    repo.create.assert_not_awaited()
    work.commit.assert_not_awaited()


@pytest.mark.parametrize("which", ["type", "source", "audit", "commit"])
async def test_snapshot_changes_or_atomic_failures_never_return_success(which):
    service, actor, repo, work, _, meta = case()
    if which == "type":
        original = repo.type.return_value
        repo.type.side_effect = [original, replace(original, dedup_key_id="other")]
    elif which == "source":
        original = repo.source.return_value
        repo.source.side_effect = [
            original,
            replace(original, metadata=replace(meta, owner_id=uuid4())),
        ]
    else:
        getattr(repo if which == "audit" else work, which).side_effect = RuntimeError("fixture")
    with pytest.raises((DataUnavailableError, RuntimeError)):
        await service.set_status(actor, meta.id, 0, "published", "request")
    if which != "commit":
        work.commit.assert_not_awaited()


def existing(meta, actor, *, revision=1, status="published"):
    now = datetime.now(UTC)
    return Publication(
        meta.id, meta.type_id, status, revision, now, now, actor.user_id, actor.user_id, bytes(32)
    )


async def test_noop_withdraw_republish_and_revision_overflow():
    service, actor, repo, work, protector, meta = case()
    first = existing(meta, actor)
    repo.get.return_value = first
    assert await service.set_status(actor, meta.id, 1, "published", "request") == (first, False)
    repo.audit.assert_not_awaited()
    work.commit.assert_not_awaited()
    withdrawn, created = await service.set_status(actor, meta.id, 1, "withdrawn", "request")
    assert withdrawn.revision == 2 and not created
    assert withdrawn.created_at == first.created_at and withdrawn.fingerprint == first.fingerprint
    assert protector.decrypt.call_count == 1  # Withdrawal does not decrypt.
    repo.get.return_value = withdrawn
    published, _ = await service.set_status(actor, meta.id, 2, "published", "request")
    assert published.revision == 3 and published.fingerprint == first.fingerprint
    repo.get.return_value = replace(first, revision=2147483647)
    with pytest.raises(PublicationConflict):
        await service.set_status(actor, meta.id, 2147483647, "withdrawn", "request")


@pytest.mark.parametrize(
    "expected,target,allocated,code",
    [
        (0, "published", False, "DATA_PUBLICATION_CONFLICT"),
        (1, "withdrawn", True, "DATA_ALREADY_ALLOCATED"),
    ],
)
async def test_stale_revision_and_allocated_withdrawal(expected, target, allocated, code):
    service, actor, repo, work, _, meta = case()
    repo.get.return_value = existing(meta, actor)
    repo.allocated.return_value = allocated
    with pytest.raises(PublicationConflict) as error:
        await service.set_status(actor, meta.id, expected, target, "request")
    assert error.value.code == code
    repo.update.assert_not_awaited()
    work.commit.assert_not_awaited()


@pytest.mark.parametrize(
    "filters",
    [
        PublicationFilter(page=0),
        PublicationFilter(page_size=101),
        PublicationFilter(page=True),
        PublicationFilter(status="other"),
    ],
)
def test_filter_boundaries(filters):
    with pytest.raises(DataValidationError):
        filters.validate()


async def test_read_requires_recent_reauthentication():
    service, actor, repo, _, _, meta = case()
    user, credential = repo.identity.return_value
    repo.identity.return_value = user, replace(credential, reauthenticated_at=None)
    with pytest.raises(IdentityReauthenticationRequired):
        await service.page(actor, PublicationFilter())
    with pytest.raises(IdentityReauthenticationRequired):
        await service.get(actor, meta.id)
