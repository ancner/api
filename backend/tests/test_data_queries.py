"""Read scope, current credentials and audit-before-delivery boundaries."""

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from test_data_types import identity

from api_platform.application.data_crypto import (
    DataUnavailableError,
    EncryptedPayload,
    PayloadContext,
)
from api_platform.application.data_queries import RecordFilter, RecordQueryService
from api_platform.application.data_records import RecordCandidate, RecordMetadata
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import (
    IdentityForbidden,
    IdentityNotFound,
    IdentityReauthenticationRequired,
    StoredToken,
    TokenMetadata,
)
from api_platform.domain.data_rules import DataValidationError
from api_platform.infrastructure.data_json import decode_payload


def case(role="user", token=False, permissions=None):
    user, credential, actor = identity()
    grants = frozenset(permissions or {"data.read", "data.payload.read"})
    user = replace(user, role=role, permissions=grants, machine_permissions=grants)
    if token:
        now = datetime.now(UTC)
        credential = StoredToken(
            TokenMetadata(
                uuid4(),
                actor.user_id,
                "fixture",
                now,
                now + timedelta(hours=1),
                actor.user_id,
                None,
                grants,
            ),
            bytes(32),
        )
        actor = replace(actor, token=True, credential_id=credential.metadata.id, digest=bytes(32))
    meta = RecordMetadata(uuid4(), uuid4(), actor.user_id, uuid4(), datetime.now(UTC), {})
    stored = RecordCandidate(
        meta,
        PayloadContext(meta.id, meta.type_id, meta.owner_id, bytes(32), "e1", "d1"),
        EncryptedPayload(bytes(12), bytes(16)),
    )
    repo = SimpleNamespace(
        identity=AsyncMock(return_value=(user, credential)),
        page=AsyncMock(return_value=([meta], 1)),
        get=AsyncMock(return_value=meta),
        encrypted=AsyncMock(return_value=stored),
        audit=AsyncMock(),
    )
    work = SimpleNamespace(queries=repo, commit=AsyncMock())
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

    protector = Mock(decrypt=Mock(side_effect=decrypt))
    return (
        RecordQueryService(factory, protector, decode_payload),
        actor,
        repo,
        work,
        protector,
        meta,
    )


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
async def test_list_scope_is_passed_to_repository(role, token, all_visible):
    service, actor, repo, _, protector, _ = case(role, token)
    await service.page(actor, RecordFilter())
    assert repo.page.await_args.args[0].owner_id == (None if all_visible else actor.user_id)
    repo.audit.assert_not_awaited()
    protector.decrypt.assert_not_called()
    await service.page(actor, RecordFilter(submission_id=uuid4()))
    assert repo.page.await_args.args[0].owner_id == actor.user_id
    if not all_visible:
        with pytest.raises(IdentityForbidden):
            await service.page(actor, RecordFilter(owner_id=uuid4()))


@pytest.mark.parametrize(
    "role,token,owner_only",
    [
        ("user", False, True),
        ("admin", False, True),
        ("super_admin", False, False),
        ("super_admin", True, True),
        ("api_user", True, True),
    ],
)
async def test_original_has_independent_scope_and_audit_before_delivery(role, token, owner_only):
    service, actor, repo, work, _, meta = case(role, token, {"data.payload.read"})
    assert await service.payload(actor, meta.id, "request") == {"password": "synthetic-sensitive"}
    assert repo.encrypted.await_args.args[1] == (actor.user_id if owner_only else None)
    repo.audit.assert_awaited_once_with(actor.user_id, meta, "human", "request")
    work.commit.assert_awaited_once()
    with pytest.raises(IdentityForbidden):
        await service.get(actor, meta.id)


async def test_metadata_does_not_grant_original_and_hidden_record_is_not_found():
    service, actor, repo, _, protector, meta = case(permissions={"data.read"})
    with pytest.raises(IdentityForbidden):
        await service.payload(actor, meta.id, "request")
    protector.decrypt.assert_not_called()
    repo.get.return_value = None
    with pytest.raises(IdentityNotFound):
        await service.get(actor, meta.id)


@pytest.mark.parametrize("timestamp", [None, "expired", "future"])
async def test_human_original_requires_recent_reauthentication(timestamp):
    service, actor, repo, _, protector, meta = case()
    user, credential = repo.identity.return_value
    checked = (
        None
        if timestamp is None
        else datetime.now(UTC) + timedelta(minutes=-6 if timestamp == "expired" else 1)
    )
    repo.identity.return_value = user, replace(credential, reauthenticated_at=checked)
    with pytest.raises(IdentityReauthenticationRequired):
        await service.payload(actor, meta.id, "request")
    protector.decrypt.assert_not_called()


@pytest.mark.parametrize("failure", ["crypto", "decoded", "revoked", "changed", "audit", "commit"])
async def test_failed_original_is_never_delivered(failure):
    service, actor, repo, work, protector, meta = case()
    if failure == "crypto":
        protector.decrypt.side_effect = DataUnavailableError()
    elif failure == "decoded":
        protector.decrypt.side_effect = None
        protector.decrypt.return_value = b"[]"
    elif failure == "revoked":
        user, credential = repo.identity.return_value
        repo.identity.side_effect = [
            (user, credential),
            (
                user,
                replace(credential, state=replace(credential.state, revoked_at=datetime.now(UTC))),
            ),
        ]
    elif failure == "changed":
        candidate = repo.encrypted.return_value
        repo.encrypted.side_effect = [
            candidate,
            replace(candidate, encrypted=EncryptedPayload(bytes(12), bytes(17))),
        ]
    elif failure == "audit":
        repo.audit.side_effect = RuntimeError("synthetic audit failure")
    else:
        work.commit.side_effect = RuntimeError("synthetic commit failure")
    error = (
        AuthenticationFailed
        if failure == "revoked"
        else (RuntimeError if failure in {"audit", "commit"} else DataUnavailableError)
    )
    with pytest.raises(error):
        await service.payload(actor, meta.id, "request")
    if failure not in {"audit", "commit"}:
        repo.audit.assert_not_awaited()
    if failure != "commit":
        work.commit.assert_not_awaited()


@pytest.mark.parametrize(
    "filters",
    [
        RecordFilter(page=True),
        RecordFilter(page_size=101),
        RecordFilter(page=0),
        RecordFilter(created_from=datetime(2026, 1, 1)),
        RecordFilter(
            created_from=datetime(2026, 1, 2, tzinfo=UTC),
            created_to=datetime(2026, 1, 1, tzinfo=UTC),
        ),
    ],
)
async def test_internal_query_cannot_bypass_bounds(filters):
    service, actor, repo, _, _, _ = case()
    with pytest.raises(DataValidationError):
        await service.page(actor, filters)
    repo.page.assert_not_awaited()
