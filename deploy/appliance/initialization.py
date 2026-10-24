"""Single deployment executor: fresh migrations, then idempotent binding verification."""

import asyncio
import subprocess
import sys
from collections.abc import Awaitable
from pathlib import Path
from typing import cast

import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory

from api_platform.bootstrap.resources import open_resources
from api_platform.bootstrap.settings import Settings
from api_platform.infrastructure.identity_schema import identity_guard
from appliance.configuration import load
from appliance.setup_code import cleanup
from appliance.storage import atomic, locked, parse_state, read, require


async def schema_state() -> tuple[str | None, bool]:
    async with open_resources(Settings()) as resources, resources.sessions() as session:
        require(await cast(Awaitable[bool], resources.redis.ping()))
        require((await session.scalar(sa.text("SHOW server_version"))).split()[0] == "17.11")
        require((await resources.redis.info("server"))["redis_version"] == "7.4.7")
        version = await session.scalar(sa.text("SELECT to_regclass('public.alembic_version')"))
        if version is None:
            require(
                await session.scalar(
                    sa.text(
                        "SELECT count(*) FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid=c.relnamespace "
                        "WHERE n.nspname='public'"
                    )
                )
                == 0
            )
            return None, False
        heads = list(
            (await session.execute(sa.text("SELECT version_num FROM alembic_version"))).scalars()
        )
        expected = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
        require(heads == [expected])
        row = (await session.execute(sa.select(identity_guard.c.bootstrapped_at))).one()
        return expected, row[0] is not None


async def initialize(directory: Path = Path("/run/control")) -> None:
    values, public = load(control_root=directory)
    with locked(directory), locked(directory, ".setup.lock"):
        state = parse_state(read(directory / "state.json", 10001))
        require(
            state["phase"]
            in {
                "CONFIGURED",
                "DEPENDENCIES_READY",
                "SCHEMA_READY",
                "KEYS_BOUND",
                "SETUP_PENDING",
                "CREATING_ADMIN",
                "READY",
            }
        )
        head, initialized = await schema_state()
        if head is None:
            require(
                state["phase"] in {"CONFIGURED", "DEPENDENCIES_READY"} and not state["consumed"]
            )
            atomic(directory / "state.json", dict(state, phase="DEPENDENCIES_READY"))
            load(control_root=directory, migration=True)
            result = await asyncio.to_thread(
                subprocess.run,
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                capture_output=True,
                timeout=120,
                check=False,
            )
            require(result.returncode == 0)
            load(control_root=directory)
            head, initialized = await schema_state()
            require(head is not None and not initialized)
        else:
            require(not state["consumed"] or initialized)
        stable = state["phase"] in {"SETUP_PENDING", "CREATING_ADMIN", "READY", "KEYS_BOUND"}
        if not stable:
            atomic(directory / "state.json", dict(state, phase="SCHEMA_READY"))
        from api_platform.bootstrap.register_data_keys import register as data
        from api_platform.bootstrap.register_task_keys import register as tasks

        if not stable:
            if values["API_DATA_ENABLED"] == "true":
                await data()
            if values["API_DEVICE_TASKS_ENABLED"] == "true":
                await tasks()
            atomic(directory / "state.json", dict(state, phase="KEYS_BOUND"))
        else:
            from api_platform.bootstrap.auth_resources import open_app_resources

            async with open_app_resources(Settings()):
                pass  # Existing startup validates all historical bindings, without writing.
        # A READY installation may not silently lose its bootstrap singleton.
        require(not state["consumed"] or initialized)
        atomic(
            directory / "state.json",
            {
                "phase": "READY" if initialized else "SETUP_PENDING",
                "consumed": initialized,
            },
        )
        if initialized:
            cleanup(directory, public)
    print("Automatic migration and key bindings verified; administrator setup state preserved.")
