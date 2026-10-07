import os

import pytest
from identity_support import identity_engine  # noqa: F401 - shared pytest fixture

from api_platform.bootstrap.settings import Settings


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--require-services",
        action="store_true",
        help="Fail instead of skipping acceptance when isolated service URLs are missing.",
    )


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption("--require-services"):
        missing = [
            name for name in ("TEST_DATABASE_URL", "TEST_REDIS_URL") if not os.environ.get(name)
        ]
        if missing:
            raise pytest.UsageError("Missing isolated service configuration: " + ", ".join(missing))


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in os.environ:
        if name.startswith("API_"):
            monkeypatch.delenv(name)


@pytest.fixture
def settings() -> Settings:
    # Synthetic addresses: unit tests must not connect to these services.
    return Settings(
        environment="test",
        database_url="postgresql+asyncpg://test:unit-test-only@127.0.0.1/test_only",
        redis_url="redis://:unit-test-only@127.0.0.1:6379/15",
    )
