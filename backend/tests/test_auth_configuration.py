import base64
import json
from unittest.mock import AsyncMock, Mock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr, ValidationError

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.bootstrap.app import create_app
from api_platform.bootstrap.auth_resources import open_app_resources, open_identity_resources
from api_platform.bootstrap.auth_settings import AuthSettings
from api_platform.bootstrap.settings import Settings


@pytest.fixture(scope="module")
def auth_values() -> dict[str, object]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    public = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return dict(
        environment="test",
        jwt_private_key=SecretStr(private),
        jwt_public_keys={"current": SecretStr(public)},
        jwt_active_kid="current",
        jwt_issuer="test-only",
        jwt_audience="test-only",
        csrf_key=SecretStr(base64.urlsafe_b64encode(b"x" * 32).decode()),
        allowed_origins=["https://internal.example"],
    )


def test_auth_configuration_is_required() -> None:
    with pytest.raises(ValidationError):
        AuthSettings(environment="production")


def test_configuration_reads_environment_and_masks_secrets(
    auth_values: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    for key, value in auth_values.items():
        if key != "environment":
            monkeypatch.setenv(
                "API_AUTH_" + key.upper(),
                json.dumps(value, default=lambda secret: secret.get_secret_value())
                if isinstance(value, (dict, list))
                else value.get_secret_value()
                if isinstance(value, SecretStr)
                else str(value),
            )
    config = AuthSettings(environment="test")
    assert config.jwt_active_kid == "current"
    assert config.access_tokens()
    assert "PRIVATE KEY" not in repr(config) and "PUBLIC KEY" not in config.model_dump_json()
    assert config.csrf_key.get_secret_value() not in repr(config)


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "null",
        "https://*.example",
        "https://user:secret@example.com",
        "https://example.com/",
        "https://example.com/path",
        "https://example.com?secret=x",
        "https://example.com#secret",
        "https://example.com:0",
        "https://example.com:65536",
        "https://example.com\\other",
        "https://example.com\r\n",
        "http://example.com",
        "http://localhost",
        "https://EXAMPLE.com",
    ],
)
def test_rejects_invalid_origins(auth_values: dict[str, object], origin: str) -> None:
    with pytest.raises(ValidationError):
        AuthSettings(**{**auth_values, "allowed_origins": [origin]})


def test_localhost_exception_never_in_production(auth_values: dict[str, object]) -> None:
    for origin in ("http://localhost:5173", "http://127.0.0.1:5173", "http://[::1]:5173"):
        config = AuthSettings(
            **{**auth_values, "development_cookie_insecure": True, "allowed_origins": [origin]}
        )
        assert config.allowed_origins == [origin]
        with pytest.raises(ValidationError):
            AuthSettings(
                **{
                    **auth_values,
                    "environment": "production",
                    "development_cookie_insecure": True,
                    "allowed_origins": [origin],
                }
            )
    with pytest.raises(ValidationError):
        AuthSettings(
            **{
                **auth_values,
                "development_cookie_insecure": True,
                "allowed_origins": ["http://not-local.example"],
            }
        )


@pytest.mark.parametrize(
    "csrf",
    [
        "secret",
        "!!!!",
        base64.urlsafe_b64encode(b"x" * 31).decode(),
        base64.urlsafe_b64encode(b"x" * 129).decode(),
    ],
)
def test_csrf_config_failure_does_not_echo_key(auth_values: dict[str, object], csrf: str) -> None:
    with pytest.raises(ValidationError) as failure:
        AuthSettings(**{**auth_values, "csrf_key": csrf})
    assert csrf not in str(failure.value)


async def test_app_refuses_missing_auth_before_opening_database(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = Mock(side_effect=AssertionError("Database must not be created"))
    monkeypatch.setattr("api_platform.bootstrap.resources.create_async_engine", engine)
    app = create_app(settings)
    with pytest.raises(ValidationError):
        async with app.router.lifespan_context(app):
            pass
    engine.assert_not_called()


async def test_identity_resources_close_on_failure(
    auth_values: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    config = AuthSettings(**auth_values)
    close = AsyncMock()
    monkeypatch.setattr("api_platform.bootstrap.auth_resources.PasswordWorker.aclose", close)
    with pytest.raises(RuntimeError):
        async with open_identity_resources(config) as resources:
            assert resources.csrf_key.get_secret_value() == b"x" * 32
            assert config.csrf_key.get_secret_value() not in repr(resources)
            raise RuntimeError("test failure")
    close.assert_awaited_once()


async def test_policy_initialization_failure_closes_worker(
    auth_values: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    close = AsyncMock()
    monkeypatch.setattr("api_platform.bootstrap.auth_resources.PasswordWorker.aclose", close)
    monkeypatch.setattr(
        "api_platform.bootstrap.auth_resources.Argon2Passwords", Mock(side_effect=RuntimeError)
    )
    with pytest.raises(RuntimeError):
        async with open_identity_resources(AuthSettings(**auth_values)):
            pass
    close.assert_awaited_once()


async def test_app_resources_validate_and_remain_lazy(
    settings: Settings, auth_values: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    config = AuthSettings(**auth_values)
    monkeypatch.setattr(
        "api_platform.bootstrap.auth_resources.AuthSettings", Mock(return_value=config)
    )
    monkeypatch.setattr(
        "asyncpg.connect", AsyncMock(side_effect=AssertionError("Unexpected database IO"))
    )
    monkeypatch.setattr(
        "redis.asyncio.Redis.execute_command",
        AsyncMock(side_effect=AssertionError("Unexpected Redis IO")),
    )
    async with open_app_resources(settings) as resources:
        assert resources.identity is not None
        assert resources.bootstrap_work() is not resources.bootstrap_work()
        assert resources.data is None


async def test_enabled_data_requires_keys_before_database_creation(
    settings: Settings, auth_values: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "api_platform.bootstrap.auth_resources.AuthSettings",
        Mock(return_value=AuthSettings(**auth_values)),
    )
    monkeypatch.setenv("API_DATA_ENABLED", "true")
    engine = Mock(side_effect=AssertionError("Database must not be created"))
    monkeypatch.setattr("api_platform.bootstrap.resources.create_async_engine", engine)
    with pytest.raises(DataUnavailableError):
        async with open_app_resources(settings):
            pass
    engine.assert_not_called()
