"""Role, credential, temporary-account and reauthentication boundaries."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from api_platform.application.data_types import DataActor, authorize
from api_platform.application.identity_sessions import (
    AuthenticationFailed,
    SessionState,
    SessionUser,
)
from api_platform.application.identity_tokens import (
    IdentityForbidden,
    IdentityPasswordChangeRequired,
    IdentityReauthenticationRequired,
    StoredToken,
    TokenMetadata,
    TokenSession,
    TokenUser,
)


def identity():
    now = datetime.now(UTC)
    user = TokenUser(
        SessionUser(uuid4(), "human", "active", 1, False, None),
        "super_admin",
        frozenset({"data.type.read", "data.type.manage"}),
        frozenset({"data.type.read"}),
    )
    state = SessionState(
        uuid4(),
        user.state.id,
        1,
        bytes(32),
        now + timedelta(hours=1),
        now + timedelta(days=1),
        None,
    )
    session = TokenSession(state, now)
    actor = DataActor(user.state.id, state.id, access_expires_at=now + timedelta(minutes=10))
    return user, session, actor


async def test_superadmin_read_and_recent_management():
    user, session, actor = identity()
    repo = Mock(identity=AsyncMock(return_value=(user, session)))
    assert await authorize(repo, actor, manage=True) == user
    assert await authorize(repo, actor, manage=False) == user


@pytest.mark.parametrize("role", ["admin", "user", "api_user"])
async def test_even_injected_management_permission_does_not_bypass_role_upper_bound(role):
    user, session, actor = identity()
    with pytest.raises(IdentityForbidden):
        await authorize(
            Mock(identity=AsyncMock(return_value=(replace(user, role=role), session))),
            actor,
            manage=True,
        )


@pytest.mark.parametrize("change", [None, "expired", "future"])
async def test_management_requires_current_five_minute_reauthentication(change):
    user, session, actor = identity()
    timestamp = (
        None
        if change is None
        else datetime.now(UTC) + timedelta(minutes=1 if change == "future" else -6)
    )
    repo = Mock(
        identity=AsyncMock(return_value=(user, replace(session, reauthenticated_at=timestamp)))
    )
    with pytest.raises(IdentityReauthenticationRequired):
        await authorize(repo, actor, manage=True)
    assert await authorize(repo, actor, manage=False) == user


async def test_api_token_requires_explicit_scope_and_cannot_manage_for_superadmin_owner():
    user, _, actor = identity()
    now = datetime.now(UTC)
    meta = TokenMetadata(
        uuid4(),
        user.state.id,
        "fixture",
        now,
        now + timedelta(days=1),
        user.state.id,
        None,
        frozenset({"data.type.read"}),
    )
    stored = StoredToken(meta, bytes(32))
    actor = DataActor(user.state.id, meta.id, token=True, digest=bytes(32))
    repo = Mock(identity=AsyncMock(return_value=(user, stored)))
    assert await authorize(repo, actor, manage=False) == user
    with pytest.raises(IdentityForbidden):
        await authorize(repo, actor, manage=True)
    repo.identity.return_value = (
        user,
        replace(stored, metadata=replace(meta, scopes=frozenset({"profile.read"}))),
    )
    with pytest.raises(IdentityForbidden):
        await authorize(repo, actor, manage=False)
    repo.identity.return_value = user, stored
    with pytest.raises(AuthenticationFailed):
        await authorize(repo, replace(actor, digest=bytes([1]) * 32), manage=False)


@pytest.mark.parametrize("change", ["disabled", "temporary", "revoked", "epoch", "expired-jwt"])
async def test_current_identity_and_credential_are_revalidated(change):
    user, session, actor = identity()
    error = AuthenticationFailed
    if change == "disabled":
        user = replace(user, state=replace(user.state, status="disabled"))
    elif change == "temporary":
        user = replace(user, state=replace(user.state, must_change_password=True))
        error = IdentityPasswordChangeRequired
    elif change == "revoked":
        session = replace(session, state=replace(session.state, revoked_at=datetime.now(UTC)))
    elif change == "epoch":
        user = replace(user, state=replace(user.state, auth_epoch=2))
    else:
        actor = replace(actor, access_expires_at=datetime.now(UTC) - timedelta(seconds=1))
    with pytest.raises(error):
        await authorize(Mock(identity=AsyncMock(return_value=(user, session))), actor, manage=False)
