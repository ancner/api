"""Controlled task-key metadata registration; never called by application startup."""

import asyncio
import sys
from collections.abc import Sequence

from api_platform.bootstrap.resources import open_resources
from api_platform.bootstrap.settings import Settings
from api_platform.bootstrap.task_settings import TaskSettings
from api_platform.infrastructure.task_keys import register_task_bindings


async def register() -> None:
    keys = TaskSettings().key_ring()
    async with open_resources(Settings()) as resources:
        async with resources.sessions() as session, session.begin():
            await register_task_bindings(session, keys)


def main(arguments: Sequence[str] | None = None) -> int:
    args = sys.argv[1:] if arguments is None else arguments
    if args:
        print(
            "Arguments are not accepted. Supply controlled environment configuration.",
            file=sys.stderr,
        )
        return 2
    try:
        asyncio.run(register())
    except KeyboardInterrupt:
        return 130
    except Exception:
        print(
            "Task key registration failed. Check configuration and migration state.",
            file=sys.stderr,
        )
        return 1
    print("Task key bindings verified and registered.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
