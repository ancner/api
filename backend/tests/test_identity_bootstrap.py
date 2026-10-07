import getpass
import warnings
from unittest.mock import AsyncMock, Mock

import pytest

from api_platform.application.identity_bootstrap import BootstrapConflict, initialize_administrator
from api_platform.bootstrap.initialize_admin import main


async def test_bootstrap_hash_before_lock_and_commit_after_audit() -> None:
    steps = []

    async def hash_password(password: str, username: str) -> str:
        steps.append("hash")
        assert username == "first_admin"
        return "hash-only"

    async def lock() -> bool:
        steps.append("lock")
        return True

    async def add(value: object) -> None:
        steps.append("user")

    async def audit(*args: object) -> None:
        steps.append("audit")

    async def mark(*args: object) -> None:
        steps.append("marker")

    async def commit() -> None:
        steps.append("commit")

    repository = Mock(
        lock_and_check_available=AsyncMock(side_effect=lock),
        add_administrator=AsyncMock(side_effect=add),
        add_bootstrap_audit=AsyncMock(side_effect=audit),
        mark_initialized=AsyncMock(side_effect=mark),
    )
    work = AsyncMock()
    work.__aenter__.return_value = work
    work.__aexit__.return_value = False
    work.bootstrap = repository
    work.commit.side_effect = commit
    await initialize_administrator(
        lambda: work,
        Mock(hash=AsyncMock(side_effect=hash_password)),
        username=" FIRST_ADMIN ",
        display_name="First administrator",
        password="synthetic-password",
    )
    assert steps == ["hash", "lock", "user", "audit", "marker", "commit"]
    administrator = repository.add_administrator.call_args.args[0]
    assert administrator.password_hash == "hash-only"
    assert "hash-only" not in repr(administrator)


async def test_bootstrap_conflict_does_not_write_or_commit() -> None:
    work = AsyncMock()
    work.__aenter__.return_value = work
    work.__aexit__.return_value = False
    work.bootstrap = Mock(
        lock_and_check_available=AsyncMock(return_value=False), add_administrator=AsyncMock()
    )
    with pytest.raises(BootstrapConflict):
        await initialize_administrator(
            lambda: work,
            Mock(hash=AsyncMock(return_value="hash-only")),
            username="first_admin",
            display_name="Administrator",
            password="synthetic",
        )
    work.commit.assert_not_awaited()
    work.bootstrap.add_administrator.assert_not_awaited()


def test_cli_never_echoes_arguments_or_requires_non_tty(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(["--password", "synthetic-password-secret"]) == 2
    assert "synthetic-password-secret" not in capsys.readouterr().err
    monkeypatch.setattr("sys.stdin.isatty", Mock(return_value=False))
    assert main([]) == 2


def test_cli_hidden_input_and_sanitized_failure(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin.isatty", Mock(return_value=True))
    monkeypatch.setattr("builtins.input", Mock(side_effect=["first_admin", "Administrator"]))
    monkeypatch.setattr("getpass.getpass", Mock(side_effect=["secret-password", "secret-password"]))
    initialize = AsyncMock(side_effect=RuntimeError("secret-password postgres://secret"))
    monkeypatch.setattr("api_platform.bootstrap.initialize_admin.initialize", initialize)
    assert main([]) == 1
    captured = capsys.readouterr()
    assert "secret-password" not in captured.err + captured.out
    initialize.assert_awaited_once()


def test_cli_refuses_echoed_password_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin.isatty", Mock(return_value=True))
    monkeypatch.setattr("builtins.input", Mock(side_effect=["first_admin", "Administrator"]))

    def warning(*args: object) -> str:
        warnings.warn("Hidden input unavailable", getpass.GetPassWarning, stacklevel=1)
        return "never-consumed"

    monkeypatch.setattr("getpass.getpass", warning)
    initialize = AsyncMock()
    monkeypatch.setattr("api_platform.bootstrap.initialize_admin.initialize", initialize)
    assert main([]) == 1
    initialize.assert_not_awaited()
