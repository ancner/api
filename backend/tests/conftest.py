import os
from pathlib import Path

import pytest
from identity_support import identity_engine  # noqa: F401 - shared pytest fixture
from machine_contract_support import machine_response_guard as machine_response_guard
from machine_contract_support import pytest_sessionfinish as pytest_sessionfinish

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


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.failed and call.excinfo is not None:
        terminal = item.config.pluginmanager.get_plugin("terminalreporter")
        if terminal is not None:
            frame = call.excinfo.traceback[-1]
            # --tb=no remains: no exception messages, SQL, fixture values or locals.
            terminal.write_line(
                f"Failure location: {Path(str(frame.path)).name}:{frame.lineno + 1} "
                f"({call.excinfo.type.__name__})"
            )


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
