"""ADR-026 foundation; observations never grant business access."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from api_platform.application.identity_http import profile_summary
from api_platform.application.identity_sessions import SessionUser
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    StoredToken,
    TokenMetadata,
    TokenUser,
    authenticate_token,
    issue_token,
)
from api_platform.bootstrap.app import create_app
from api_platform.bootstrap.settings import Settings
from api_platform.domain.device_presence import observe_presence
from api_platform.infrastructure.token_security import CredentialTokenSecurity

NOW = datetime(2026, 10, 17, tzinfo=UTC)


@pytest.mark.parametrize(
    "delta,state,reason",
    [
        (0, "online", None),
        (179.999, "online", None),
        (180, "offline", None),
        (181, "offline", None),
        (-0.001, "unknown", "clock_anomaly"),
    ],
)
def test_exact_threshold_and_clock_anomaly(delta, state, reason):
    recent = NOW - timedelta(seconds=delta)
    result = observe_presence(
        status="active", auth_epoch=3, heartbeat_epoch=3, last_heartbeat_at=recent, checked_at=NOW
    )
    assert result.state == state and result.reason == reason
    assert result.last_heartbeat_at == recent


@pytest.mark.parametrize("epoch,recent", [(None, None), (1, NOW), (2, NOW + timedelta(days=1))])
def test_new_epoch_ignores_old_observation_even_with_future_timestamp(epoch, recent):
    result = observe_presence(
        status="active",
        auth_epoch=3,
        heartbeat_epoch=epoch,
        last_heartbeat_at=recent,
        checked_at=NOW,
    )
    assert result.state == "unreported" and result.last_heartbeat_at is None
    assert result.reason is None


def test_disabled_is_never_reported_as_physical_offline_or_online():
    result = observe_presence(
        status="disabled", auth_epoch=2, heartbeat_epoch=1, last_heartbeat_at=NOW, checked_at=NOW
    )
    assert result.state == "unknown" and result.reason == "device_disabled"
    assert result.last_heartbeat_at is None


@pytest.mark.parametrize(
    "changes",
    [
        {"auth_epoch": True},
        {"auth_epoch": 0},
        {"auth_epoch": 9223372036854775808},
        {"heartbeat_epoch": True},
        {"heartbeat_epoch": None},
        {"last_heartbeat_at": None},
        {"last_heartbeat_at": NOW.replace(tzinfo=None)},
        {"checked_at": NOW.replace(tzinfo=None)},
        {"offline_after_seconds": True},
        {"offline_after_seconds": 29},
        {"status": "online"},
    ],
)
def test_invalid_persistent_or_clock_facts_do_not_silently_become_offline(changes):
    values = dict(
        status="active", auth_epoch=1, heartbeat_epoch=1, last_heartbeat_at=NOW, checked_at=NOW
    )
    with pytest.raises(ValueError):
        observe_presence(**(values | changes))


async def test_default_config_and_presence_routes_require_management(settings):
    assert settings.device_presence_enabled is False
    assert settings.device_heartbeat_interval_seconds == 60
    assert settings.device_offline_after_seconds == 180
    with pytest.raises(RuntimeError, match="requires device management"):
        create_app(settings.model_copy(update={"device_presence_enabled": True}))
    app = create_app(
        settings.model_copy(
            update={
                "devices_enabled": True,
                "device_presence_enabled": True,
            }
        )
    )
    for application, expected in [(app, 503), (create_app(settings), 404)]:
        async with AsyncClient(
            transport=ASGITransport(application), base_url="https://platform.example.test"
        ) as client:
            for path in ["/api/v1/device-heartbeats", "/api/v1/device-presence"]:
                result = await client.request(
                    "POST" if path.endswith("heartbeats") else "GET", path
                )
                assert result.status_code == expected
                assert result.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "changes",
    [
        {"device_presence_enabled": True},
        {"device_heartbeat_interval_seconds": 9},
        {"device_heartbeat_interval_seconds": 601},
        {"device_offline_after_seconds": 29},
        {"device_offline_after_seconds": 3601},
        {"device_heartbeat_interval_seconds": 61},
    ],
)
def test_bad_presence_config_rejected_without_weakening_other_settings(settings, changes):
    with pytest.raises(ValidationError):
        Settings(**(settings.model_dump() | changes))


def test_valid_config_boundaries(settings):
    for interval, threshold in [(10, 30), (60, 180), (600, 1800), (600, 3600)]:
        configured = Settings(
            **(
                settings.model_dump()
                | dict(
                    devices_enabled=True,
                    device_presence_enabled=True,
                    device_heartbeat_interval_seconds=interval,
                    device_offline_after_seconds=threshold,
                )
            )
        )
        assert configured.device_offline_after_seconds == threshold


@pytest.mark.parametrize(
    "role,machine,bound,expected",
    [
        (
            "super_admin",
            False,
            False,
            {"device.presence.read": ["all"], "device.heartbeat": ["machine"]},
        ),
        ("admin", False, False, {}),
        ("user", False, False, {}),
        ("api_user", True, False, {}),
        ("api_user", True, True, {"device.heartbeat": ["self"]}),
        ("super_admin", True, True, {}),
    ],
)
def test_presence_profile_distinguishes_delegation_reading_and_machine_binding(
    role, machine, bound, expected
):
    granted = frozenset(
        {"profile.read", "device.read", "device.manage", "device.presence.read", "device.heartbeat"}
    )
    for enabled in [False, True]:
        result = profile_summary(
            uuid4(),
            "machine" if machine else "human",
            role,
            granted,
            machine=machine,
            devices_enabled=True,
            presence_enabled=enabled,
            device_managed=bound,
        )
        actual = {
            a: v
            for a, v in result["ranges"].items()
            if a in {"device.heartbeat", "device.presence.read"}
        }
        assert actual == (expected if enabled else {})
    temporary = profile_summary(
        uuid4(),
        "human",
        "super_admin",
        granted,
        machine=False,
        devices_enabled=True,
        presence_enabled=True,
        temporary=True,
    )
    assert not ({"device.heartbeat", "device.presence.read"} & set(temporary["actions"]))


def token_work():
    work = MagicMock()
    work.__aenter__ = AsyncMock(return_value=work)
    work.__aexit__ = AsyncMock(return_value=False)
    work.tokens.create = AsyncMock()
    work.tokens.audit = AsyncMock()
    work.commit = AsyncMock()
    return work


@pytest.mark.parametrize(
    "enabled,bound,permitted", [(False, True, False), (True, False, False), (True, True, True)]
)
async def test_heartbeat_issuance_requires_switch_binding_and_existing_intersection(
    enabled, bound, permitted
):
    grant = frozenset({"profile.read", "device.heartbeat", "device.manage"})
    owner = TokenUser(
        SessionUser(uuid4(), "human", "active", 1, False, None), "super_admin", grant, frozenset()
    )
    target = TokenUser(
        SessionUser(uuid4(), "machine", "active", 1, False, None), "api_user", grant, grant, bound
    )
    work = token_work()
    reference = ActorReference(owner.state.id, uuid4())

    async def run():
        return await issue_token(
            lambda: work,
            CredentialTokenSecurity(),
            actor=reference,
            target_id=target.state.id,
            name="heartbeat",
            scopes=frozenset({"device.heartbeat"}),
            presence_enabled=enabled,
        )

    with patch(
        "api_platform.application.identity_tokens._locked",
        AsyncMock(return_value=(owner, target, Mock(reauthenticated_at=datetime.now(UTC)))),
    ):
        if permitted:
            token = await run()
            assert token.metadata.scopes == frozenset({"device.heartbeat"})
            work.commit.assert_awaited_once()
        else:
            with pytest.raises(IdentityForbidden):
                await run()
            work.tokens.create.assert_not_awaited()
            work.commit.assert_not_awaited()
    # Enabling the feature cannot bypass the owner's existing permission intersection.
    reduced = replace(owner, permissions=grant - {"device.heartbeat"})
    with patch(
        "api_platform.application.identity_tokens._locked",
        AsyncMock(
            return_value=(
                reduced,
                replace(target, device_managed=True),
                Mock(reauthenticated_at=datetime.now(UTC)),
            )
        ),
    ):
        with pytest.raises(IdentityForbidden):
            await issue_token(
                lambda: work,
                CredentialTokenSecurity(),
                actor=reference,
                target_id=target.state.id,
                name="heartbeat",
                scopes=frozenset({"device.heartbeat"}),
                presence_enabled=True,
            )


@pytest.mark.parametrize(
    "bound,scopes,expected",
    [
        (False, {"profile.read", "device.heartbeat"}, {"profile.read"}),
        (True, {"profile.read", "device.heartbeat"}, {"profile.read", "device.heartbeat"}),
        (True, {"profile.read"}, {"profile.read"}),
    ],
)
async def test_runtime_binding_mask_and_no_automatic_scope_upgrade(bound, scopes, expected):
    security = CredentialTokenSecurity()
    secret = security.new()
    now = datetime.now(UTC)
    user = TokenUser(
        SessionUser(uuid4(), "machine", "active", 1, False, None),
        "api_user",
        frozenset({"profile.read", "device.heartbeat"}),
        frozenset({"profile.read", "device.heartbeat"}),
        bound,
    )
    work = token_work()
    work.tokens.token = AsyncMock(
        return_value=StoredToken(
            TokenMetadata(
                secret.id,
                user.state.id,
                "fixture",
                now - timedelta(seconds=1),
                now + timedelta(days=1),
                uuid4(),
                None,
                frozenset(scopes),
            ),
            secret.digest,
        )
    )
    work.tokens.user = AsyncMock(return_value=user)
    identity = await authenticate_token(
        lambda: work, security, Mock(check=AsyncMock()), value=secret.value
    )
    assert identity.permissions == frozenset(expected)
    assert identity.device_managed is bound
