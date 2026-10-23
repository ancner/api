"""Fixed deployment actions; never execute caller-supplied commands."""

import asyncio
import os
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path

from appliance.configuration import load, prepare
from appliance.storage import require


def main(args: Sequence[str]) -> None:
    require(len(args) == 1)
    action = args[0]
    if action == "prepare":
        prepare()
    elif action == "initialize":
        from appliance.initialization import initialize

        asyncio.run(initialize())
    elif action == "serve":
        load()
        os.execvp(
            "uvicorn",
            [
                "uvicorn",
                "appliance.web:create_app",
                "--factory",
                "--host",
                "0.0.0.0",
                "--port",
                "8000",
                "--no-proxy-headers",
                "--no-access-log",
                "--log-config",
                "logging.json",
                "--limit-concurrency",
                "256",
                "--timeout-keep-alive",
                "5",
            ],
        )
    else:
        raise ValueError()


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (Exception, KeyboardInterrupt) as error:
        frames = [
            Path(frame.filename).name + ":" + str(frame.lineno)
            for frame in traceback.extract_tb(error.__traceback__)
            if Path(frame.filename).name
            in {
                "launch.py",
                "configuration.py",
                "initialization.py",
                "storage.py",
            }
        ]
        print(
            "Automatic deployment refused; source="
            + ",".join(frames[-3:])
            + "; preserve data; private values suppressed.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
