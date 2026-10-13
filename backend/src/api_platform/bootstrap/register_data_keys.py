"""Operator-only environment-based registration. Never runs as part of startup."""

import asyncio
import sys
from collections.abc import Sequence

from api_platform.bootstrap.data_settings import DataSettings
from api_platform.bootstrap.resources import open_resources
from api_platform.bootstrap.settings import Settings
from api_platform.infrastructure.data_keys import register_bindings


async def register() -> None:
    keys = DataSettings().key_ring()
    async with open_resources(Settings()) as resources:
        async with resources.sessions() as session, session.begin():
            await register_bindings(session, keys)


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
            "Data key registration failed. Check configuration and migration state.",
            file=sys.stderr,
        )
        return 1
    print("Data key bindings verified and registered.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
