import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError

from api_platform.application.identity_login import create_prelogin_context, login
from api_platform.application.identity_sessions import (
    AuthenticationCsrfFailed,
    AuthenticationFailed,
)
from api_platform.infrastructure.login_limiter import RedisLoginLimiter
from api_platform.infrastructure.prelogin import RedisPreloginStore
from api_platform.infrastructure.refresh_limiter import (
    AuthenticationLimiterUnavailable,
    AuthenticationRateLimited,
)
from api_platform.infrastructure.session_security import CredentialSessionSecurity


async def test_bad_origin_cannot_create_or_consume_context() -> None:
    store = Mock(create=AsyncMock(), consume=AsyncMock())
    security = CredentialSessionSecurity(Mock(), b"k" * 32, ("https://good.test",))
    with pytest.raises(AuthenticationCsrfFailed):
        await create_prelogin_context(security, store, origin="https://bad.test")
    store.create.assert_not_awaited()


async def test_context_values_hidden_and_only_digest_written() -> None:
    redis = Mock(set=AsyncMock(return_value=True))
    store = RedisPreloginStore(redis)
    result = await store.create()
    assert result.prelogin_token not in repr(result)
    assert result.csrf_token not in repr(result)
    arguments = redis.set.await_args
    assert result.prelogin_token not in str(arguments) and result.csrf_token not in str(arguments)
    assert arguments.kwargs == dict(ex=300, nx=True)


@pytest.mark.parametrize("value", ["", "a" * 42, "中" * 43, "A" * 42 + "B"])
async def test_malformed_context_refused_without_redis(value: str) -> None:
    redis = Mock(eval=AsyncMock())
    with pytest.raises(AuthenticationCsrfFailed):
        await RedisPreloginStore(redis).consume(value, "A" * 43)
    redis.eval.assert_not_awaited()


async def test_redis_failure_does_not_bypass_prelogin_or_echo_details() -> None:
    redis = Mock(set=AsyncMock(side_effect=ConnectionError("private details")))
    with pytest.raises(AuthenticationLimiterUnavailable) as failure:
        await RedisPreloginStore(redis).create()
    assert "private" not in str(failure.value)
    factory = Mock()
    security = CredentialSessionSecurity(Mock(), b"k" * 32, ("https://good.test",))
    store = Mock(consume=AsyncMock(side_effect=AuthenticationLimiterUnavailable))
    with pytest.raises(AuthenticationLimiterUnavailable):
        await login(
            factory,
            security,
            Mock(),
            store,
            Mock(check_ip=AsyncMock()),
            dummy_hash="unused",
            username="username",
            password="not tested",
            prelogin_token="unused",
            csrf_token="unused",
            origin="https://good.test",
            client_address="::1",
        )
    factory.assert_not_called()


async def test_login_limit_keys_are_purpose_separated_and_fail_closed() -> None:
    limiter = RedisLoginLimiter(Mock(get=AsyncMock(return_value="5")))
    with pytest.raises(AuthenticationRateLimited):
        await limiter.check_username("username")
    assert "username" not in limiter.username_key("username")
    assert limiter.ip_key("2001:db8::1") == limiter.ip_key("2001:0db8::1")
    limiter._redis.get.return_value = "invalid"
    with pytest.raises(AuthenticationLimiterUnavailable):
        await limiter.check_username("username")


async def test_unknown_login_uses_dummy_password_work_and_same_generic_failure() -> None:
    work = MagicMock()
    work.__aenter__.return_value = work
    work.sessions.find_login = AsyncMock(return_value=None)
    passwords = Mock(verify=AsyncMock(return_value=False))
    store = Mock(consume=AsyncMock())
    limiter = Mock(check_ip=AsyncMock(), check_username=AsyncMock(), failed=AsyncMock())
    security = CredentialSessionSecurity(Mock(), b"k" * 32, ("https://good.test",))
    with pytest.raises(AuthenticationFailed) as failure:
        await login(
            lambda: work,
            security,
            passwords,
            store,
            limiter,
            dummy_hash="dummy-hash",
            username="UNKNOWN",
            password="test password for verification",
            prelogin_token="opaque",
            csrf_token="opaque",
            origin="https://good.test",
            client_address="::1",
        )
    passwords.verify.assert_awaited_once_with("test password for verification", "dummy-hash")
    work.__aexit__.assert_awaited_once()
    assert str(failure.value) == "Authentication failed"
    limiter.failed.assert_awaited_once_with("unknown")


@pytest.fixture
async def isolated_redis():
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.skip("TEST_REDIS_URL not supplied")
    redis = Redis.from_url(url, decode_responses=True, socket_timeout=3)
    try:
        yield redis
    finally:
        await redis.aclose()


@pytest.mark.integration
async def test_real_prelogin_consumption_is_atomic_and_secret_free(isolated_redis: Redis) -> None:
    store = RedisPreloginStore(isolated_redis)
    context = await store.create()
    key = store.key(context.prelogin_token)
    try:
        assert 0 < await isolated_redis.ttl(key) <= 300
        saved = await isolated_redis.get(key)
        assert saved and saved != context.csrf_token and len(saved) == 64
        await store.validate(context.prelogin_token, context.csrf_token)
        await store.validate(context.prelogin_token, context.csrf_token)
        assert await isolated_redis.exists(key)
        results = await asyncio.gather(
            *(store.consume(context.prelogin_token, context.csrf_token) for _ in range(10)),
            return_exceptions=True,
        )
        assert sum(result is None for result in results) == 1
        assert sum(isinstance(result, AuthenticationCsrfFailed) for result in results) == 9
        assert not await isolated_redis.exists(key)
    finally:
        await isolated_redis.delete(key)


@pytest.mark.integration
async def test_bad_csrf_and_expired_context_fail(isolated_redis: Redis) -> None:
    store = RedisPreloginStore(isolated_redis)
    context = await store.create()
    key = store.key(context.prelogin_token)
    try:
        with pytest.raises(AuthenticationCsrfFailed):
            await store.consume(context.prelogin_token, "A" * 43)
        assert await isolated_redis.exists(key)
        await isolated_redis.expire(key, 0)  # Only this test's exact random key.
        with pytest.raises(AuthenticationCsrfFailed):
            await store.consume(context.prelogin_token, context.csrf_token)
    finally:
        await isolated_redis.delete(key)


@pytest.mark.integration
async def test_login_failure_counter_and_attempt_window(isolated_redis: Redis) -> None:
    limiter = RedisLoginLimiter(isolated_redis)
    username = "test_" + uuid4().hex
    address = "fd00:" + ":".join(f"{uuid4().int & 65535:x}" for _ in range(7))
    keys = [limiter.username_key(username), limiter.ip_key(address)]
    try:
        await asyncio.gather(*(limiter.failed(username) for _ in range(5)))
        assert 0 < await isolated_redis.ttl(keys[0]) <= 900
        with pytest.raises(AuthenticationRateLimited):
            await limiter.check_username(username)
        results = await asyncio.gather(
            *(limiter.check_ip(address) for _ in range(40)), return_exceptions=True
        )
        assert sum(result is None for result in results) == 30
        assert sum(isinstance(result, AuthenticationRateLimited) for result in results) == 10
        assert 0 < await isolated_redis.ttl(keys[1]) <= 60
    finally:
        await isolated_redis.delete(*keys)
