"""Disposable CI-only administrator process faults; no secret values are printed."""

import asyncio
import json
import os
import signal
import sys
from pathlib import Path

import sqlalchemy as sa
from appliance.configuration import load
from appliance.setup_code import FILENAME, bound_code
from appliance.setup_service import SetupService
from appliance.storage import parse_state, read, require

from api_platform.bootstrap.auth_resources import open_app_resources
from api_platform.bootstrap.settings import Settings

PHASES = {"BEFORE_COMMIT", "AFTER_COMMIT", "BEFORE_DELETE", "AFTER_DELETE"}


def stop(phase):
    print("Automatic administrator hard-exit checkpoint: " + phase, flush=True)
    os.kill(os.getpid(), signal.SIGKILL)


async def run(action, phase):
    _, public = load()
    directory = Path("/run/control")
    async with open_app_resources(Settings()) as resources:
        service = SetupService(resources)
        if action == "check":
            initialized = await service.database_initialized()
            require(initialized == (phase != "BEFORE_COMMIT"))
            async with resources.sessions() as session:
                require(
                    await session.scalar(sa.text("SELECT count(*) FROM users")) == int(initialized)
                )
            state = parse_state(read(directory / "state.json", 10001))
            require(
                state["phase"]
                == ("CREATING_ADMIN" if phase in {"BEFORE_COMMIT", "AFTER_COMMIT"} else "READY")
            )
            require((directory / FILENAME).exists() == (phase != "AFTER_DELETE"))
            print(
                "Automatic administrator checkpoint persisted state and real database verified: "
                + phase
            )
            return
        credentials = json.load(sys.stdin)
        require(set(credentials) == {"username", "password", "setup_code"})
        require(bound_code(directory, public) == credentials["setup_code"])
        if phase in {"BEFORE_COMMIT", "AFTER_COMMIT"}:
            work_type = type(resources.bootstrap_work())
            original = work_type.commit

            async def commit(work):
                if phase == "BEFORE_COMMIT":
                    stop(
                        phase
                    )  # All administrator/role/audit rows written; transaction not committed.
                await original(work)
                stop(phase)

            work_type.commit = commit
        else:
            from appliance import setup_service

            original = setup_service.cleanup

            def cleanup(*args):
                if phase == "BEFORE_DELETE":
                    stop(phase)
                require(original(*args))
                stop(phase)

            setup_service.cleanup = cleanup
        await service.create(
            credentials["setup_code"], credentials["username"], "Fault CI", credentials["password"]
        )
        raise RuntimeError("Fixed checkpoint not reached")


if __name__ == "__main__":
    try:
        require(os.environ.get("CI") == "true" and os.environ.get("CI_PROJECT_ID") == "4")
        require(os.environ.get("CI_SERVER_HOST") == "git.anid.cn")
        require(len(sys.argv) == 3 and sys.argv[1] in {"crash", "check"} and sys.argv[2] in PHASES)
        asyncio.run(run(sys.argv[1], sys.argv[2]))
    except Exception:
        print("Automatic setup checkpoint refused; private values suppressed.", file=sys.stderr)
        raise SystemExit(1) from None
