import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from api_platform.application.identity_bootstrap import initialize_administrator
from api_platform.application.identity_sessions import (
    AuthenticationFailed,
    logout_session,
    refresh_session,
    validate_access_session,
)
from api_platform.infrastructure.credentials import issue_credential, session_csrf
from api_platform.infrastructure.identity_bootstrap import SqlBootstrapWork
from api_platform.infrastructure.identity_schema import (
    auth_sessions,
    refresh_credentials,
    security_audit_events,
    users,
)
from api_platform.infrastructure.identity_sessions import SqlSessionRepository, SqlSessionWork
from api_platform.infrastructure.session_security import CredentialSessionSecurity

pytestmark = pytest.mark.integration
ORIGIN = "https://platform.example.test"


@pytest.fixture
async def session_case(identity_engine: AsyncEngine) -> dict:
    factory = async_sessionmaker(identity_engine, expire_on_commit=False)
    user = await initialize_administrator(
        lambda: SqlBootstrapWork(factory),
        Mock(hash=AsyncMock(return_value="fixture-hash")),
        username="admin_test",
        display_name="Test",
        password="unused",
    )
    session = uuid4()
    nonce, key = secrets.token_bytes(32), secrets.token_bytes(32)
    refresh = issue_credential("refresh")
    now = datetime.now(UTC)
    async with identity_engine.begin() as connection:
        await connection.execute(
            auth_sessions.insert().values(
                id=session,
                user_id=user,
                auth_epoch=1,
                csrf_nonce=nonce,
                created_at=now,
                last_refreshed_at=now,
                idle_expires_at=now + timedelta(hours=24),
                absolute_expires_at=now + timedelta(days=7),
            )
        )
        await connection.execute(
            refresh_credentials.insert().values(
                id=refresh.id,
                session_id=session,
                secret_digest=refresh.digest,
                created_at=now,
                expires_at=now + timedelta(hours=24),
            )
        )
    tokens = Mock(issue=Mock(return_value="ephemeral-access-result"))
    return dict(
        user=user,
        session=session,
        refresh=refresh,
        now=now,
        factory=factory,
        tokens=tokens,
        security=CredentialSessionSecurity(tokens, key, (ORIGIN,)),
        csrf=session_csrf(key, session, nonce),
        limiter=Mock(check_ip=AsyncMock(), check_session=AsyncMock()),
    )


async def rotate(case: dict, **changes: object) -> object:
    arguments = dict(
        refresh_token=case["refresh"].value,
        origin=ORIGIN,
        csrf_token=case["csrf"],
        client_address="::1",
    )
    arguments.update(changes)
    return await refresh_session(
        lambda: SqlSessionWork(case["factory"]),
        case["security"],
        case["limiter"],
        **arguments,
    )


async def read_session(engine: AsyncEngine) -> sa.RowMapping:
    async with engine.connect() as connection:
        return (await connection.execute(sa.select(auth_sessions))).mappings().one()


async def test_rotation_commits_digest_only_and_stable_csrf(
    identity_engine: AsyncEngine,
    session_case: dict,
) -> None:
    case = session_case
    result = await rotate(case)
    async with identity_engine.connect() as connection:
        credentials = (await connection.execute(sa.select(refresh_credentials))).mappings().all()
        assert len(credentials) == 2
        assert sum(row["consumed_at"] is None for row in credentials) == 1
        assert case["refresh"].value not in str(credentials)
        assert result.refresh_token not in str(credentials)
        assert result.refresh_token not in repr(result)
        assert result.access_token not in repr(result)
        actions = (await connection.scalars(sa.select(security_audit_events.c.action))).all()
        assert actions.count("session.refresh") == 1
    second = await rotate(case, refresh_token=result.refresh_token)
    assert second.refresh_token != result.refresh_token
    case["limiter"].check_ip.assert_awaited()
    case["limiter"].check_session.assert_awaited()


async def test_concurrent_refresh_one_rotation_then_committed_family_revocation(
    identity_engine: AsyncEngine,
    session_case: dict,
) -> None:
    case = session_case
    barrier = asyncio.Barrier(2)

    async def synchronize(_: object) -> None:
        await barrier.wait()

    case["limiter"].check_session.side_effect = synchronize
    results = await asyncio.gather(rotate(case), rotate(case), return_exceptions=True)
    assert sum(isinstance(result, AuthenticationFailed) for result in results) == 1
    assert sum(not isinstance(result, BaseException) for result in results) == 1
    state = await read_session(identity_engine)
    assert state["revocation_reason"] == "refresh_replay"
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(refresh_credentials))
            == 2
        )
        actions = (await connection.scalars(sa.select(security_audit_events.c.action))).all()
        assert actions.count("session.refresh") == actions.count("session.refresh_replay") == 1
    with pytest.raises(AuthenticationFailed):
        await validate_access_session(
            lambda: SqlSessionWork(case["factory"]),
            user_id=case["user"],
            session_id=case["session"],
        )


async def test_expired_consumed_secret_still_revokes_live_family(
    identity_engine: AsyncEngine,
    session_case: dict,
) -> None:
    await rotate(session_case)
    async with identity_engine.begin() as connection:
        await connection.execute(
            refresh_credentials.update()
            .where(refresh_credentials.c.id == session_case["refresh"].id)
            .values(
                created_at=session_case["now"] - timedelta(days=2),
                expires_at=session_case["now"] - timedelta(seconds=1),
            )
        )
    with pytest.raises(AuthenticationFailed):
        await rotate(session_case)
    assert (await read_session(identity_engine))["revocation_reason"] == "refresh_replay"


@pytest.mark.parametrize("kind", ["secret", "origin", "csrf", "unicode_csrf", "unknown"])
async def test_invalid_request_cannot_revoke_or_rotate(
    identity_engine: AsyncEngine,
    session_case: dict,
    kind: str,
) -> None:
    case = session_case
    await rotate(case)  # Old credential is consumed; a counterfeit must not trigger replay.
    changes = {
        "secret": dict(refresh_token=case["refresh"].value[:-43] + "A" * 43),
        "origin": dict(origin="https://attacker.example.test"),
        "csrf": dict(csrf_token="A" * 43),
        "unicode_csrf": dict(csrf_token="中" * 43),
        "unknown": dict(refresh_token=issue_credential("refresh").value),
    }
    with pytest.raises(AuthenticationFailed):
        await rotate(case, **changes[kind])
    assert (await read_session(identity_engine))["revoked_at"] is None
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(refresh_credentials))
            == 2
        )


@pytest.mark.parametrize("failure", ["audit", "sign", "commit"])
async def test_failed_rotation_rolls_back_every_change(
    identity_engine: AsyncEngine,
    session_case: dict,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    if failure == "audit":
        monkeypatch.setattr(SqlSessionRepository, "audit", AsyncMock(side_effect=RuntimeError))
    elif failure == "sign":
        session_case["tokens"].issue.side_effect = RuntimeError
    else:
        monkeypatch.setattr(SqlSessionWork, "commit", AsyncMock(side_effect=RuntimeError))
    with pytest.raises(RuntimeError):
        await rotate(session_case)
    async with identity_engine.connect() as connection:
        credential = (await connection.execute(sa.select(refresh_credentials))).mappings().one()
        assert credential["consumed_at"] is None
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(security_audit_events))
            == 1
        )  # Only bootstrap.
    assert (await read_session(identity_engine))["last_refreshed_at"] == session_case["now"]


async def test_replay_audit_failure_rolls_back_revocation(
    identity_engine: AsyncEngine,
    session_case: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await rotate(session_case)
    monkeypatch.setattr(SqlSessionRepository, "audit", AsyncMock(side_effect=RuntimeError))
    with pytest.raises(RuntimeError):
        await rotate(session_case)
    assert (await read_session(identity_engine))["revoked_at"] is None


async def test_logout_is_idempotent_and_does_not_need_redis(
    identity_engine: AsyncEngine,
    session_case: dict,
) -> None:
    case = session_case
    for _ in range(2):
        await logout_session(
            lambda: SqlSessionWork(case["factory"]),
            case["security"],
            refresh_token=case["refresh"].value,
            origin=ORIGIN,
            csrf_token=case["csrf"],
        )
    assert (await read_session(identity_engine))["revocation_reason"] == "logout"
    async with identity_engine.connect() as connection:
        actions = (await connection.scalars(sa.select(security_audit_events.c.action))).all()
        assert actions.count("session.logout") == 1
    case["limiter"].check_ip.assert_not_awaited()


@pytest.mark.parametrize("invalid", ["disabled", "epoch", "idle", "absolute", "password"])
async def test_current_database_state_invalidates_access_and_refresh(
    identity_engine: AsyncEngine,
    session_case: dict,
    invalid: str,
) -> None:
    case = session_case
    async with identity_engine.begin() as connection:
        if invalid in {"disabled", "epoch", "password"}:
            values = dict(status="disabled") if invalid == "disabled" else dict(auth_epoch=2)
            if invalid == "password":
                values = dict(
                    must_change_password=True,
                    password_expires_at=case["now"] - timedelta(seconds=1),
                )
            await connection.execute(users.update().values(**values))
        else:
            values = dict(
                created_at=case["now"] - timedelta(days=8),
                last_refreshed_at=case["now"] - timedelta(days=2),
                idle_expires_at=case["now"] - timedelta(seconds=1),
            )
            if invalid == "absolute":
                values["absolute_expires_at"] = case["now"] - timedelta(seconds=1)
            await connection.execute(auth_sessions.update().values(**values))
    with pytest.raises(AuthenticationFailed):
        await validate_access_session(
            lambda: SqlSessionWork(case["factory"]),
            user_id=case["user"],
            session_id=case["session"],
        )
    with pytest.raises(AuthenticationFailed):
        await rotate(case)


async def test_rotation_does_not_extend_absolute_deadline(
    identity_engine: AsyncEngine,
    session_case: dict,
) -> None:
    deadline = session_case["now"] + timedelta(hours=2)
    async with identity_engine.begin() as connection:
        await connection.execute(
            auth_sessions.update().values(
                idle_expires_at=deadline,
                absolute_expires_at=deadline,
            )
        )
    result = await rotate(session_case)
    assert result.refresh_expires_at == deadline
    assert (await read_session(identity_engine))["idle_expires_at"] == deadline


async def test_limiter_failure_leaves_session_and_credential_unchanged(
    identity_engine: AsyncEngine,
    session_case: dict,
) -> None:
    session_case["limiter"].check_session.side_effect = RuntimeError("limiter unavailable")
    with pytest.raises(RuntimeError):
        await rotate(session_case)
    async with identity_engine.connect() as connection:
        credential = (await connection.execute(sa.select(refresh_credentials))).mappings().one()
        assert credential["consumed_at"] is None
    assert (await read_session(identity_engine))["revoked_at"] is None


async def test_logout_audit_failure_rolls_back_revocation(
    identity_engine: AsyncEngine,
    session_case: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(SqlSessionRepository, "audit", AsyncMock(side_effect=RuntimeError))
    with pytest.raises(RuntimeError):
        await logout_session(
            lambda: SqlSessionWork(session_case["factory"]),
            session_case["security"],
            refresh_token=session_case["refresh"].value,
            origin=ORIGIN,
            csrf_token=session_case["csrf"],
        )
    assert (await read_session(identity_engine))["revoked_at"] is None


async def test_access_rejects_subject_mismatch_and_missing_session(
    session_case: dict,
) -> None:
    case = session_case
    valid = await validate_access_session(
        lambda: SqlSessionWork(case["factory"]), user_id=case["user"], session_id=case["session"]
    )
    assert valid.id == case["user"]
    for user_id, session_id in ((uuid4(), case["session"]), (case["user"], uuid4())):
        with pytest.raises(AuthenticationFailed):
            await validate_access_session(
                lambda: SqlSessionWork(case["factory"]), user_id=user_id, session_id=session_id
            )
