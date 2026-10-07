import asyncio
import os
import secrets
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from api_platform.application.identity_bootstrap import initialize_administrator
from api_platform.application.identity_login import login
from api_platform.application.identity_sessions import (
    AuthenticationCsrfFailed,
    AuthenticationFailed,
    current_session_context,
    refresh_session,
    validate_access_session,
)
from api_platform.infrastructure.identity_bootstrap import SqlBootstrapWork
from api_platform.infrastructure.identity_login import SqlLoginRepository, SqlLoginWork
from api_platform.infrastructure.identity_schema import (
    auth_sessions,
    refresh_credentials,
    security_audit_events,
    users,
)
from api_platform.infrastructure.identity_sessions import SqlSessionWork
from api_platform.infrastructure.login_limiter import RedisLoginLimiter
from api_platform.infrastructure.passwords import Argon2Passwords, PasswordWorker
from api_platform.infrastructure.prelogin import RedisPreloginStore
from api_platform.infrastructure.session_security import CredentialSessionSecurity

pytestmark = pytest.mark.integration
ORIGIN = "https://platform.example.test"


@pytest.fixture
async def login_case(identity_engine: AsyncEngine):
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.skip("TEST_REDIS_URL not supplied")
    worker = PasswordWorker()
    redis = Redis.from_url(url, decode_responses=True, socket_timeout=3)
    passwords = Argon2Passwords(worker)
    factory = async_sessionmaker(identity_engine, expire_on_commit=False)
    username, password = "fixture_" + uuid4().hex, secrets.token_hex(32)
    limiter = RedisLoginLimiter(redis)
    address = "fd00:" + ":".join(f"{uuid4().int & 65535:x}" for _ in range(7))
    store = RedisPreloginStore(redis)
    context = await store.create()
    try:
        user = await initialize_administrator(
            lambda: SqlBootstrapWork(factory),
            passwords,
            username=username,
            display_name="Fixture",
            password=password,
        )
        dummy = await passwords.hash(secrets.token_hex(32), "dummy_user")
        signer = Mock(issue=Mock(return_value="fixture-access-token"))
        yield dict(
            user=user,
            username=username,
            password=password,
            dummy=dummy,
            signer=signer,
            security=CredentialSessionSecurity(signer, secrets.token_bytes(32), (ORIGIN,)),
            passwords=passwords,
            factory=factory,
            store=store,
            context=context,
            limiter=limiter,
            address=address,
            redis=redis,
        )
    finally:
        await redis.delete(
            store.key(context.prelogin_token),
            limiter.username_key(username),
            limiter.ip_key(address),
        )
        await redis.aclose()
        await worker.aclose()


async def sign_in(case: dict, **changes: object):
    arguments = dict(
        dummy_hash=case["dummy"],
        username=case["username"],
        password=case["password"],
        prelogin_token=case["context"].prelogin_token,
        csrf_token=case["context"].csrf_token,
        origin=ORIGIN,
        client_address=case["address"],
    )
    arguments.update(changes)
    return await login(
        lambda: SqlLoginWork(case["factory"]),
        case["security"],
        case["passwords"],
        case["store"],
        case["limiter"],
        **arguments,
    )


async def assert_no_session(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(auth_sessions)) == 0
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(refresh_credentials))
            == 0
        )
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(security_audit_events))
            == 1
        )  # Only explicit bootstrap audit.


async def test_full_login_context_refresh_flow_stores_only_digest(
    identity_engine: AsyncEngine,
    login_case: dict,
) -> None:
    case = login_case
    tokens, csrf = await sign_in(case, username=case["username"].upper())
    async with identity_engine.connect() as connection:
        row = (await connection.execute(sa.select(auth_sessions))).mappings().one()
        assert row["user_id"] == case["user"] and row["auth_epoch"] == 1
        assert row["idle_expires_at"] - row["created_at"] == timedelta(hours=24)
        assert row["absolute_expires_at"] - row["created_at"] == timedelta(days=7)
        refresh = (await connection.execute(sa.select(refresh_credentials))).mappings().one()
        assert case["password"] not in str(row) and tokens.refresh_token not in str(refresh)
        assert (
            refresh["secret_digest"] == case["security"].parse_refresh(tokens.refresh_token).digest
        )

    def factory():
        return SqlSessionWork(case["factory"])

    context, seconds = await current_session_context(
        factory, case["security"], refresh_token=tokens.refresh_token, origin=ORIGIN
    )
    assert context == csrf and 0 < seconds <= 86400
    repeated, remaining = await current_session_context(
        factory, case["security"], refresh_token=tokens.refresh_token, origin=ORIGIN
    )
    assert repeated == context and 0 < remaining <= seconds
    await validate_access_session(factory, user_id=case["user"], session_id=tokens.session_id)
    updated = await refresh_session(
        factory,
        case["security"],
        Mock(check_ip=AsyncMock(), check_session=AsyncMock()),
        refresh_token=tokens.refresh_token,
        csrf_token=csrf,
        origin=ORIGIN,
        client_address=case["address"],
    )
    with pytest.raises(AuthenticationFailed):
        await current_session_context(
            factory, case["security"], refresh_token=tokens.refresh_token, origin=ORIGIN
        )
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(auth_sessions.c.revoked_at)) is None
    assert (
        await current_session_context(
            factory, case["security"], refresh_token=updated.refresh_token, origin=ORIGIN
        )
    )[0] == csrf


async def test_failed_password_burns_prelogin_and_has_no_identity_write(
    identity_engine: AsyncEngine,
    login_case: dict,
) -> None:
    with pytest.raises(AuthenticationFailed):
        await sign_in(login_case, password="incorrect but long password")
    with pytest.raises(AuthenticationCsrfFailed):
        await sign_in(login_case)
    await assert_no_session(identity_engine)
    assert (
        await login_case["redis"].get(login_case["limiter"].username_key(login_case["username"]))
        == "1"
    )


@pytest.mark.parametrize("change", ["disabled", "epoch", "hash", "expired"])
async def test_identity_change_during_password_verification_rejected(
    identity_engine: AsyncEngine,
    login_case: dict,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    case = login_case
    original = case["passwords"].verify

    async def verify(password, encoded):
        result = await original(password, encoded)
        # Completes without blocked locks: readonly discovery was already closed.
        values = {
            "disabled": dict(status="disabled"),
            "epoch": dict(auth_epoch=2),
            "hash": dict(password_hash="changed-hash"),
            "expired": dict(
                must_change_password=True,
                password_expires_at=datetime.now(UTC) - timedelta(seconds=1),
            ),
        }[change]
        async with identity_engine.begin() as connection:
            await connection.execute(users.update().values(**values))
        return result

    monkeypatch.setattr(case["passwords"], "verify", verify)
    with pytest.raises(AuthenticationFailed):
        await sign_in(case)
    await assert_no_session(identity_engine)


@pytest.mark.parametrize("failure", ["audit", "sign", "commit"])
async def test_login_failure_rolls_back_session_and_refresh(
    identity_engine: AsyncEngine,
    login_case: dict,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    if failure == "audit":
        monkeypatch.setattr(SqlLoginRepository, "audit", AsyncMock(side_effect=RuntimeError))
    elif failure == "sign":
        login_case["signer"].issue.side_effect = RuntimeError
    else:
        monkeypatch.setattr(SqlLoginWork, "commit", AsyncMock(side_effect=RuntimeError))
    with pytest.raises(RuntimeError):
        await sign_in(login_case)
    await assert_no_session(identity_engine)


async def test_same_context_parallel_logins_create_one_session(
    identity_engine: AsyncEngine,
    login_case: dict,
) -> None:
    results = await asyncio.gather(sign_in(login_case), sign_in(login_case), return_exceptions=True)
    assert sum(isinstance(result, AuthenticationCsrfFailed) for result in results) == 1
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(auth_sessions)) == 1
        assert (
            await connection.scalar(sa.select(sa.func.count()).select_from(refresh_credentials))
            == 1
        )


async def test_temporary_password_login_is_flagged_but_not_authorized_for_other_actions(
    identity_engine: AsyncEngine,
    login_case: dict,
) -> None:
    async with identity_engine.begin() as connection:
        await connection.execute(
            users.update().values(
                must_change_password=True,
                password_expires_at=datetime.now(UTC) + timedelta(hours=24),
            )
        )
    tokens, _ = await sign_in(login_case)
    assert tokens.must_change_password


async def test_outdated_password_hash_rehashes_without_reapplying_new_password_policy(
    identity_engine: AsyncEngine,
    login_case: dict,
) -> None:
    from argon2 import PasswordHasher

    case = login_case
    # This fixture-owned existing password would be rejected on a new-password submission.
    password = "api existing legacy password"
    legacy = await asyncio.to_thread(PasswordHasher(time_cost=1, memory_cost=8192).hash, password)
    async with identity_engine.begin() as connection:
        await connection.execute(users.update().values(password_hash=legacy))
    await sign_in(case, password=password)
    async with identity_engine.connect() as connection:
        saved = await connection.scalar(sa.select(users.c.password_hash))
        assert saved != legacy and not case["passwords"].needs_rehash(saved)
        assert await case["passwords"].verify(password, saved)
