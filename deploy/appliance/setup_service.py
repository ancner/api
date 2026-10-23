"""Setup service and infrastructure adapter; HTTP handlers never access SQL directly."""

import asyncio
import hashlib
import hmac
import json
from pathlib import Path

import sqlalchemy as sa

from api_platform.application.identity_bootstrap import initialize_administrator
from api_platform.infrastructure.identity_schema import identity_guard
from appliance.storage import atomic, locked, parse_state, read, require


class SetupFailure(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code
        super().__init__(code)


class SetupService:
    def __init__(self, resources, directory=Path("/run/control")):
        self.resources, self.directory = resources, directory
        self.public = json.loads(read(directory / "public.json", 10001))

    async def dependency_ready(self):
        async with asyncio.timeout(2):
            async with self.resources.sessions() as session:
                require(await session.scalar(sa.select(sa.literal(1))) == 1)
            require(await self.resources.redis.ping())

    async def database_initialized(self):
        # The guard lock waits for a prior unknown commit before declaring setup available.
        async with self.resources.sessions() as session, session.begin():
            row = (
                await session.execute(sa.select(identity_guard.c.bootstrapped_at).with_for_update())
            ).one()
            return row[0] is not None

    async def reconcile(self):
        state = parse_state(await asyncio.to_thread(read, self.directory / "state.json", 10001))
        initialized = await self.database_initialized()
        require(not state["consumed"] or initialized)
        if initialized:
            if state != {"phase": "READY", "consumed": True}:
                await asyncio.to_thread(
                    atomic, self.directory / "state.json", {"phase": "READY", "consumed": True}
                )
            return "complete"
        require(state["phase"] in {"SETUP_PENDING", "CREATING_ADMIN"})
        if state != {"phase": "SETUP_PENDING", "consumed": False}:
            await asyncio.to_thread(
                atomic, self.directory / "state.json", {"phase": "SETUP_PENDING", "consumed": False}
            )
        return "pending"

    async def status(self):
        try:
            with locked(self.directory, ".setup.lock"):
                return await self.reconcile()
        except BlockingIOError:
            return "initializing"

    async def create(self, code, username, display_name, password):
        try:
            with locked(self.directory, ".setup.lock"):
                if await self.reconcile() != "pending":
                    raise SetupFailure(409, "SETUP_COMPLETE")
                # One bounded key per installation; Redis failure must never bypass throttling.
                count = await self.resources.redis.eval(
                    "local n=redis.call('INCR',KEYS[1]); "
                    "if n==1 then redis.call('EXPIRE',KEYS[1],60) end; return n",
                    1,
                    "appliance:setup:" + self.public["installation_id"],
                )
                if count > 5:
                    raise SetupFailure(429, "SETUP_RATE_LIMITED")
                digest = hashlib.sha256(code.encode()).hexdigest()
                if not hmac.compare_digest(digest, self.public["setup_hash"]):
                    raise SetupFailure(403, "SETUP_CODE_REJECTED")
                await asyncio.to_thread(
                    atomic,
                    self.directory / "state.json",
                    {"phase": "CREATING_ADMIN", "consumed": False},
                )
                try:
                    await initialize_administrator(
                        self.resources.bootstrap_work,
                        self.resources.identity.passwords,
                        username=username,
                        display_name=display_name,
                        password=password,
                    )
                except ValueError:
                    # This is the existing pre-transaction username/password policy rejection.
                    await self.reconcile()
                    raise SetupFailure(422, "SETUP_INVALID_INPUT") from None
                await asyncio.to_thread(
                    atomic, self.directory / "state.json", {"phase": "READY", "consumed": True}
                )
        except BlockingIOError:
            raise SetupFailure(409, "SETUP_IN_PROGRESS") from None
