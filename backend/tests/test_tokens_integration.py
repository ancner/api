import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
import sqlalchemy as sa
from test_session_integration import session_case as session_case

from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    IdentityNotFound,
    IdentityPasswordChangeRequired,
    IdentityReauthenticationRequired,
    authenticate_token,
    issue_token,
    require_token_permission,
    revoke_token,
)
from api_platform.infrastructure.identity_schema import (
    api_token_permissions,
    api_tokens,
    auth_sessions,
    permissions,
    role_permissions,
    roles,
    security_audit_events,
    users,
)
from api_platform.infrastructure.identity_tokens import SqlTokenRepository, SqlTokenWork
from api_platform.infrastructure.token_security import CredentialTokenSecurity

pytestmark = pytest.mark.integration
SECURITY = CredentialTokenSecurity()


def actor(case):
    return ActorReference(case["user"], case["session"])


async def issue(case, **changes):
    args = dict(
        actor=actor(case),
        target_id=case["user"],
        name="fixture",
        scopes=frozenset({"profile.read"}),
        request_id="a" * 32,
    )
    args.update(changes)
    return await issue_token(lambda: SqlTokenWork(case["factory"]), SECURITY, **args)


async def authenticate(case, token):
    return await authenticate_token(
        lambda: SqlTokenWork(case["factory"]), SECURITY, Mock(check=AsyncMock()), value=token
    )


async def test_digest_scope_and_concurrent_idempotent_revocation(identity_engine, session_case):
    case = session_case
    issued = await issue(case)
    assert issued.token not in repr(issued) and not hasattr(issued.metadata, "digest")
    assert issued.metadata.expires_at - issued.metadata.created_at == timedelta(days=30)
    async with identity_engine.connect() as conn:
        row = (await conn.execute(sa.select(api_tokens))).mappings().one()
        assert row["secret_digest"] == SECURITY.parse(issued.token).digest
        assert issued.token not in str(row)
        assert await conn.scalar(sa.select(sa.func.count()).select_from(api_token_permissions)) == 1
    identity = await authenticate(case, issued.token)
    assert identity.permissions == frozenset({"profile.read"})
    with pytest.raises(IdentityForbidden):
        require_token_permission(identity, "token.issue")

    async def revoke():
        await revoke_token(
            lambda: SqlTokenWork(case["factory"]),
            actor=actor(case),
            target_id=case["user"],
            token_id=issued.metadata.id,
        )

    await asyncio.gather(revoke(), revoke())
    with pytest.raises(AuthenticationFailed):
        await authenticate(case, issued.token)
    async with identity_engine.connect() as conn:
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "token.revoke")
            )
            == 1
        )


@pytest.mark.parametrize(
    "scopes",
    [
        frozenset({"token.issue"}),
        frozenset({"*"}),
        frozenset({"profile.read", "data.unknown"}),
        frozenset({"data.publish.manage"}),
    ],
)
async def test_ungrantable_scopes(session_case, scopes):
    with pytest.raises(IdentityForbidden):
        await issue(session_case, scopes=scopes)


@pytest.mark.parametrize("scope", ["data.claim", "data.claim.read", "data.claim.payload.read"])
async def test_claim_scopes_are_explicit_and_rechecked(identity_engine, session_case, scope):
    legacy = await issue(session_case)
    explicit = await issue(session_case, scopes=frozenset({scope}))
    assert (await authenticate(session_case, legacy.token)).permissions == frozenset(
        {"profile.read"}
    )
    assert (await authenticate(session_case, explicit.token)).permissions == frozenset({scope})
    async with identity_engine.begin() as conn:
        role = await conn.scalar(
            sa.select(users.c.role_id).where(users.c.id == session_case["user"])
        )
        permission = await conn.scalar(
            sa.select(permissions.c.id).where(permissions.c.code == scope)
        )
        await conn.execute(
            role_permissions.delete().where(
                role_permissions.c.role_id == role, role_permissions.c.permission_id == permission
            )
        )
    identity = await authenticate(session_case, explicit.token)
    assert not identity.permissions
    with pytest.raises(IdentityForbidden):
        require_token_permission(identity, scope)
    with pytest.raises(IdentityForbidden):
        await issue(session_case, scopes=frozenset({scope}))


@pytest.mark.parametrize("failure", ["audit", "commit"])
async def test_atomic_failure(identity_engine, session_case, failure):
    owner = SqlTokenRepository if failure == "audit" else SqlTokenWork
    with patch.object(owner, failure, AsyncMock(side_effect=RuntimeError("fixture failure"))):
        with pytest.raises(RuntimeError):
            await issue(session_case)
    async with identity_engine.connect() as conn:
        for table in (api_tokens, api_token_permissions):
            assert await conn.scalar(sa.select(sa.func.count()).select_from(table)) == 0


async def test_permissions_reload_without_expansion(identity_engine, session_case):
    case = session_case
    issued = await issue(case)
    async with identity_engine.begin() as conn:
        role = await conn.scalar(sa.select(users.c.role_id).where(users.c.id == case["user"]))
        permission = await conn.scalar(
            sa.select(permissions.c.id).where(permissions.c.code == "profile.read")
        )
        await conn.execute(
            role_permissions.delete().where(
                role_permissions.c.role_id == role, role_permissions.c.permission_id == permission
            )
        )
    identity = await authenticate(case, issued.token)
    assert not identity.permissions
    with pytest.raises(IdentityForbidden):
        require_token_permission(identity, "profile.read")


@pytest.mark.parametrize("change", ["expired", "disabled", "wrong_secret"])
async def test_invalid_token_states(identity_engine, session_case, change):
    case = session_case
    issued = await issue(case)
    value = issued.token
    async with identity_engine.begin() as conn:
        if change == "expired":
            await conn.execute(
                api_tokens.update().values(
                    created_at=datetime.now(UTC) - timedelta(days=2),
                    expires_at=datetime.now(UTC) - timedelta(seconds=1),
                )
            )
        elif change == "disabled":
            await conn.execute(
                users.update().where(users.c.id == case["user"]).values(status="disabled")
            )
        else:
            value = value[:-43] + SECURITY.new().value[-43:]
    with pytest.raises(AuthenticationFailed):
        await authenticate(case, value)


@pytest.mark.parametrize(
    "change,error",
    [
        ("epoch", AuthenticationFailed),
        ("revoked_session", AuthenticationFailed),
        ("temporary", IdentityPasswordChangeRequired),
    ],
)
async def test_actor_is_rechecked(identity_engine, session_case, change, error):
    async with identity_engine.begin() as conn:
        if change == "epoch":
            await conn.execute(users.update().values(auth_epoch=2))
        elif change == "revoked_session":
            await conn.execute(
                auth_sessions.update().values(revoked_at=sa.func.now(), revocation_reason="fixture")
            )
        else:
            await conn.execute(
                users.update().values(
                    must_change_password=True,
                    password_expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
            )
    with pytest.raises(error):
        await issue(session_case)


async def test_machine_delegation_requires_reauthentication(identity_engine, session_case):
    case, machine = session_case, uuid4()
    async with identity_engine.begin() as conn:
        role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "api_user"))
        now = datetime.now(UTC)
        await conn.execute(
            users.insert().values(
                id=machine,
                username="machine_" + machine.hex,
                display_name="Fixture",
                principal_type="machine",
                role_id=role,
                status="active",
                password_hash=None,
                must_change_password=False,
                password_expires_at=None,
                auth_epoch=1,
                created_at=now,
                updated_at=now,
            )
        )
    with pytest.raises(IdentityReauthenticationRequired):
        await issue(case, target_id=machine)
    async with identity_engine.begin() as conn:
        await conn.execute(auth_sessions.update().values(reauthenticated_at=sa.func.now()))
    token = await issue(case, target_id=machine)
    assert (await authenticate(case, token.token)).principal_type == "machine"
    with pytest.raises(IdentityNotFound):
        await revoke_token(
            lambda: SqlTokenWork(case["factory"]),
            actor=actor(case),
            target_id=case["user"],
            token_id=token.metadata.id,
        )
    assert (await authenticate(case, token.token)).user_id == machine
    async with identity_engine.begin() as conn:
        await conn.execute(auth_sessions.update().values(reauthenticated_at=None))
    with pytest.raises(IdentityReauthenticationRequired):
        await revoke_token(
            lambda: SqlTokenWork(case["factory"]),
            actor=actor(case),
            target_id=machine,
            token_id=token.metadata.id,
        )
    assert (await authenticate(case, token.token)).user_id == machine
    async with identity_engine.begin() as conn:
        await conn.execute(auth_sessions.update().values(reauthenticated_at=sa.func.now()))
    await revoke_token(
        lambda: SqlTokenWork(case["factory"]),
        actor=actor(case),
        target_id=machine,
        token_id=token.metadata.id,
    )
    with pytest.raises(AuthenticationFailed):
        await authenticate(case, token.token)


async def test_revocation_audit_failure_preserves_token(identity_engine, session_case):
    case = session_case
    issued = await issue(case)
    with patch.object(SqlTokenRepository, "audit", AsyncMock(side_effect=RuntimeError)):
        with pytest.raises(RuntimeError):
            await revoke_token(
                lambda: SqlTokenWork(case["factory"]),
                actor=actor(case),
                target_id=case["user"],
                token_id=issued.metadata.id,
            )
    assert (await authenticate(case, issued.token)).token_id == issued.metadata.id
