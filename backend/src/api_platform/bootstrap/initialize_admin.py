"""Interactive operator command; never part of HTTP startup or migrations."""

import asyncio
import getpass
import sys
import warnings
from collections.abc import Sequence

from api_platform.application.identity_bootstrap import initialize_administrator
from api_platform.bootstrap.resources import open_resources
from api_platform.bootstrap.settings import Settings
from api_platform.infrastructure.passwords import Argon2Passwords, PasswordWorker


async def initialize(username: str, display_name: str, password: str) -> None:
    config = Settings()
    worker = PasswordWorker()
    try:
        passwords = Argon2Passwords(worker)
        async with open_resources(config) as resources:
            await initialize_administrator(
                resources.bootstrap_work,
                passwords,
                username=username,
                display_name=display_name,
                password=password,
            )
    finally:
        await worker.aclose()


def main(arguments: Sequence[str] | None = None) -> int:
    args = sys.argv[1:] if arguments is None else arguments
    if args:
        print("Arguments are not accepted. Use the interactive prompts.", file=sys.stderr)
        return 2
    if not sys.stdin.isatty():
        print("An interactive terminal with hidden password input is required.", file=sys.stderr)
        return 2
    try:
        username = input("Administrator username: ")
        display_name = input("Display name: ")
        with warnings.catch_warnings():
            # getpass must never fall back to echoed password input.
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Password: ")
            confirmation = getpass.getpass("Confirm password: ")
        if password != confirmation:
            print("Passwords do not match. Initialization was not attempted.", file=sys.stderr)
            return 2
        asyncio.run(initialize(username, display_name, password))
    except KeyboardInterrupt:
        return 130
    except Exception:
        # This boundary deliberately hides config, database and credential-bearing exception values.
        print(
            "Initialization failed. Check configuration and migration state; do not blindly retry.",
            file=sys.stderr,
        )
        return 1
    print("Administrator initialized. No password or signing secret is displayed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
