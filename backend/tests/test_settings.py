import pytest
from pydantic import ValidationError

from api_platform.bootstrap.settings import Settings


def test_required_config_cannot_silently_use_local_defaults() -> None:
    with pytest.raises(ValidationError) as error:
        Settings()
    assert {entry["loc"] for entry in error.value.errors()} == {("database_url",), ("redis_url",)}


def test_config_uses_environment_without_exposing_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_DATABASE_URL", "postgresql+asyncpg://user:secret@localhost/test")
    monkeypatch.setenv("API_REDIS_URL", "rediss://:secret@localhost:6380/0")
    settings = Settings()
    assert settings.database_url.get_secret_value().startswith("postgresql+asyncpg://")
    assert "secret" not in repr(settings)
    assert "secret" not in settings.model_dump_json()


@pytest.mark.parametrize(
    "url", ["", "password-secret", "sqlite:///secret", "postgresql://u:secret@h/d"]
)
def test_invalid_database_url_is_rejected_without_leaking_input(url: str) -> None:
    with pytest.raises(ValidationError) as error:
        Settings(database_url=url, redis_url="redis://localhost/0")
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("url", ["", "https://secret@example.com", "redis://", "redis://h:invalid"])
def test_invalid_redis_url_is_rejected_without_leaking_input(url: str) -> None:
    with pytest.raises(ValidationError) as error:
        Settings(database_url="postgresql+asyncpg://u@h/d", redis_url=url)
    assert "secret" not in str(error.value)


def test_invalid_pool_limits_are_rejected(settings: Settings) -> None:
    values = settings.model_dump()
    values["db_max_overflow"] = -1
    with pytest.raises(ValidationError):
        Settings(**values)
