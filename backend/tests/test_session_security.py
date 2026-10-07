import asyncio
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError

from api_platform.application.identity_sessions import (
    AuthenticationCsrfFailed,
    AuthenticationFailed,
    SessionState,
    refresh_session,
)
from api_platform.infrastructure.credentials import session_csrf
from api_platform.infrastructure.refresh_limiter import (
    AuthenticationLimiterUnavailable,
    AuthenticationRateLimited,
    RedisRefreshLimiter,
)
from api_platform.infrastructure.session_security import CredentialSessionSecurity


@pytest.mark.parametrize("origin", ["", "null", "https://good.test/", "https://evil.test"])
async def test_origin_rejected_before_limiter_or_database(origin: str) -> None:
    factory, limiter = Mock(), Mock(check_ip=AsyncMock())
    security = CredentialSessionSecurity(Mock(), b"k" * 32, ("https://good.test",))
    with pytest.raises(AuthenticationCsrfFailed):
        await refresh_session(
            factory,
            security,
            limiter,
            refresh_token="invalid",
            origin=origin,
            csrf_token="",
            client_address="::1",
        )
    factory.assert_not_called()
    limiter.check_ip.assert_not_awaited()


async def test_ip_limit_and_failure_precede_even_malformed_credential() -> None:
    factory = Mock()
    limiter = Mock(check_ip=AsyncMock(side_effect=AuthenticationLimiterUnavailable))
    security = CredentialSessionSecurity(Mock(), b"k" * 32, ("https://good.test",))
    with pytest.raises(AuthenticationLimiterUnavailable):
        await refresh_session(
            factory,
            security,
            limiter,
            refresh_token="invalid",
            origin="https://good.test",
            csrf_token="",
            client_address="::1",
        )
    factory.assert_not_called()


def test_csrf_is_bound_to_session_nonce_and_secrets_hidden() -> None:
    now = datetime.now(UTC)
    session = SessionState(
        uuid4(), uuid4(), 1, b"n" * 32, now + timedelta(hours=1), now + timedelta(days=1), None
    )
    security = CredentialSessionSecurity(Mock(), b"k" * 32, ("https://good.test",))
    security.check_csrf(session, session_csrf(b"k" * 32, session.id, session.csrf_nonce))
    with pytest.raises(AuthenticationFailed):
        security.check_csrf(session, session_csrf(b"k" * 32, uuid4(), session.csrf_nonce))
    secret = security.new_refresh()
    assert secret.value not in repr(secret)
    assert security.matches(security.parse_refresh(secret.value), secret.digest)
    with pytest.raises(AuthenticationFailed):
        security.parse_refresh("bad")


async def test_limiter_redis_failure_is_closed_and_generic() -> None:
    redis = Mock(eval=AsyncMock(side_effect=ConnectionError("private connection details")))
    limiter = RedisRefreshLimiter(redis)
    with pytest.raises(AuthenticationLimiterUnavailable) as caught:
        await limiter.check_ip("::1")
    assert "private" not in str(caught.value)
    with pytest.raises(AuthenticationLimiterUnavailable):
        await limiter.check_ip("untrusted invalid peer")


def test_limiter_keys_hide_identifiers_and_canonicalize_ipv6() -> None:
    identifier = uuid4()
    keys = RedisRefreshLimiter.keys(identifier, "2001:db8::1")
    assert str(identifier) not in str(keys) and "2001:db8" not in str(keys)
    assert keys == RedisRefreshLimiter.keys(identifier, "2001:0db8:0:0:0:0:0:1")


@pytest.mark.integration
@pytest.mark.parametrize("scope,limit", [("session", 30), ("ip", 120)])
async def test_real_redis_atomic_limit_and_bounded_ttl(scope: str, limit: int) -> None:
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.skip("TEST_REDIS_URL not supplied")
    identifier = uuid4()
    # Fresh test-owned IPv6 address avoids touching other jobs' limiter keys.
    address = "fd00:" + ":".join(
        f"{identifier.int >> shift & 65535:x}" for shift in (96, 80, 64, 48, 32, 16, 0)
    )
    redis = Redis.from_url(url, decode_responses=True, socket_timeout=3)
    limiter = RedisRefreshLimiter(redis)
    key = limiter.keys(identifier, address)[0 if scope == "session" else 1]
    try:
        operation = (
            (lambda: limiter.check_session(identifier))
            if scope == "session"
            else (lambda: limiter.check_ip(address))
        )
        results = await asyncio.gather(
            *(operation() for _ in range(limit + 10)), return_exceptions=True
        )
        assert sum(result is None for result in results) == limit
        assert sum(isinstance(result, AuthenticationRateLimited) for result in results) == 10
        assert 0 < await redis.ttl(key) <= 60
        assert int(await redis.get(key)) == limit + 10
    finally:
        await redis.delete(key)  # Delete only this fixture's exact key; never FLUSHDB.
        await redis.aclose()
