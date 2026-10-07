from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from redis.exceptions import ConnectionError

from api_platform.application.identity_sessions import (
    AuthenticationFailed,
    AuthenticationLimiterUnavailable,
    AuthenticationRateLimited,
    SessionUser,
)
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    IdentityNotFound,
    TokenIdentity,
    TokenUser,
    _scope,
    issue_token,
    require_token_permission,
)
from api_platform.infrastructure.credentials import issue_credential
from api_platform.infrastructure.token_limiter import RedisTokenLimiter
from api_platform.infrastructure.token_security import CredentialTokenSecurity


@pytest.mark.parametrize(
    "role,target,action,allowed",
    [
        ("super_admin", "super_admin", "token.issue", False),
        ("super_admin", "admin", "token.issue", False),
        ("super_admin", "user", "token.issue", False),
        ("super_admin", "api_user", "token.issue", True),
        ("admin", "api_user", "token.issue", True),
        ("user", "api_user", "token.issue", False),
        ("admin", "super_admin", "token.revoke", False),
        ("admin", "admin", "token.revoke", False),
        ("admin", "user", "token.revoke", True),
        ("admin", "api_user", "token.revoke", True),
        ("super_admin", "super_admin", "token.revoke", True),
        ("user", "user", "token.revoke", False),
    ],
)
def test_cross_user_scope(role, target, action, allowed) -> None:
    def user(code):
        return TokenUser(
            SessionUser(
                uuid4(), "machine" if code == "api_user" else "human", "active", 1, False, None
            ),
            code,
            frozenset(),
            frozenset(),
        )

    if allowed:
        _scope(user(role), user(target), action)
    else:
        hidden = role == "user" or (role == "admin" and target not in {"user", "api_user"})
        with pytest.raises(IdentityNotFound if hidden else IdentityForbidden):
            _scope(user(role), user(target), action)


@pytest.mark.parametrize(
    "changes",
    [
        {"name": ""},
        {"name": " "},
        {"name": "x" * 101},
        {"expires_in_days": 0},
        {"expires_in_days": 91},
        {"expires_in_days": True},
        {"scopes": frozenset()},
    ],
)
async def test_invalid_request_opens_no_transaction(changes) -> None:
    factory = Mock()
    args = dict(
        actor=ActorReference(uuid4(), uuid4()),
        target_id=uuid4(),
        name="agent",
        scopes=frozenset({"profile.read"}),
    )
    args.update(changes)
    with pytest.raises(ValueError):
        await issue_token(factory, CredentialTokenSecurity(), **args)
    factory.assert_not_called()


def test_purpose_and_permissions() -> None:
    security = CredentialTokenSecurity()
    token = security.new()
    assert token.value not in repr(token)
    assert security.matches(security.parse(token.value), token.digest)
    assert not security.matches(token, bytes(32))
    with pytest.raises(AuthenticationFailed):
        security.parse(issue_credential("refresh").value)
    identity = TokenIdentity(uuid4(), uuid4(), "human", "super_admin", frozenset({"profile.read"}))
    require_token_permission(identity, "profile.read")
    for action in ("token.issue", "user.role.update", "audit.read", "*"):
        with pytest.raises(IdentityForbidden):
            require_token_permission(identity, action)


@pytest.mark.parametrize(
    "result,error", [(0, AuthenticationRateLimited), (-1, AuthenticationLimiterUnavailable)]
)
async def test_limiter_denies_and_corrupt_state_fails_closed(result, error) -> None:
    with pytest.raises(error):
        await RedisTokenLimiter(Mock(eval=AsyncMock(return_value=result))).check(uuid4())


async def test_redis_failure_is_generic() -> None:
    redis = Mock(eval=AsyncMock(side_effect=ConnectionError("private-secret")))
    with pytest.raises(AuthenticationLimiterUnavailable) as failure:
        await RedisTokenLimiter(redis).check(uuid4())
    assert "private-secret" not in str(failure.value)
