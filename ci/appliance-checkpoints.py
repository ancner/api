"""Disposable CI process faults; never copied into the product image."""

import asyncio
import hashlib
import os
import signal
import sys
from pathlib import Path

from appliance import configuration, initialization
from appliance.storage import parse_state, read, require

STAGES = {
    "DEPENDENCIES_READY": ("DEPENDENCIES_READY", False),
    "MIGRATION_COMMITTED": ("DEPENDENCIES_READY", True),
    "SCHEMA_READY": ("SCHEMA_READY", True),
    "KEYS_COMMITTED": ("SCHEMA_READY", True),
    "KEYS_BOUND": ("KEYS_BOUND", True),
    "SETUP_PENDING": ("SETUP_PENDING", True),
    "READY": ("READY", True),
}


def stop(label):
    require(label in STAGES or label == "PREPARED_MATERIAL")
    print("Appliance hard-exit checkpoint reached: " + label, flush=True)
    os.kill(os.getpid(), signal.SIGKILL)


def prepare():
    original = configuration.control.write_new
    count = 0

    def write(*args):
        nonlocal count
        original(*args)
        count += 1
        if count == 3:
            stop("PREPARED_MATERIAL")

    configuration.control.write_new = write
    configuration.prepare()
    raise RuntimeError("Expected checkpoint was not reached")


def initialize(stage):
    original = initialization.atomic

    def write(path, value):
        if (stage == "MIGRATION_COMMITTED" and value["phase"] == "SCHEMA_READY") or (
            stage == "KEYS_COMMITTED" and value["phase"] == "KEYS_BOUND"
        ):
            stop(stage)
        original(path, value)
        if stage == value["phase"]:
            stop(stage)

    initialization.atomic = write
    asyncio.run(initialization.initialize())
    raise RuntimeError("Expected checkpoint was not reached")


async def check(stage):
    configuration.load()
    expected, migrated = STAGES[stage]
    require(
        parse_state(read("/run/control/state.json", 10001))
        == {
            "phase": expected,
            "consumed": stage == "READY",
        }
    )
    head, bootstrapped = await initialization.schema_state()
    require((head is not None) == migrated and bootstrapped == (stage == "READY"))
    print("Appliance persisted checkpoint and real schema verified: " + stage)


if __name__ == "__main__":
    try:
        require(sys.platform == "linux")
        require(os.environ.get("CI") == "true")
        require(os.environ.get("CI_PROJECT_ID") == "4")
        require(os.environ.get("CI_SERVER_HOST") == "git.anid.cn")
        arguments = sys.argv[1:]
        require(len(arguments) in (1, 2))
        action = arguments[0]
        if action == "prepare" and len(arguments) == 1:
            prepare()
        elif action == "fingerprint" and len(arguments) == 1:
            print(hashlib.sha256(read(Path("/data/config/bootstrap.json"), 0)).hexdigest())
        elif action in {"initialize", "check"} and len(arguments) == 2:
            require(arguments[1] in STAGES)
            if action == "initialize":
                initialize(arguments[1])
            else:
                asyncio.run(check(arguments[1]))
        else:
            require(False)
    except Exception:
        print("Appliance checkpoint refused; private values suppressed.", file=sys.stderr)
        raise SystemExit(1) from None
