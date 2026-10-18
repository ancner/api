"""Presence HTTP, independent-connection races and recovery on disposable PG17."""

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import SQLAlchemyError
from test_auth_http_integration import real_http as real_http
from test_device_presence_foundation_integration import new_device
from test_devices_integration import create, ready
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case
from test_session_integration import session_case as session_case
from test_users_integration import set_role

from api_platform.application.device_presence import HeartbeatActor, heartbeat, snapshot
from api_platform.application.identity_tokens import ActorReference, issue_token
from api_platform.bootstrap.app import create_app
from api_platform.infrastructure.device_presence import SqlPresenceRepository, SqlPresenceWork
from api_platform.infrastructure.identity_schema import (
    api_tokens,
    auth_sessions,
    device_presence,
    devices,
    permissions,
    role_permissions,
    roles,
    security_audit_events,
    users,
)
from api_platform.infrastructure.identity_tokens import SqlTokenWork
from api_platform.infrastructure.token_limiter import RedisTokenLimiter
from api_platform.infrastructure.token_security import CredentialTokenSecurity

pytestmark = pytest.mark.integration
HB = "/api/v1/device-heartbeats"
VIEW = "/api/v1/device-presence"


@pytest.fixture
def settings(settings):
    return settings.model_copy(update={"devices_enabled": True, "device_presence_enabled": True})


@pytest.fixture
async def presence_http(real_http):
    yield real_http
    _, _, case, _ = real_http
    async with case["factory"]() as session:
        keys = [
            RedisTokenLimiter.key(key) for key in await session.scalars(sa.select(api_tokens.c.id))
        ]
    if keys:
        await case["redis"].delete(*keys)


async def token(client, headers, key, scopes=None):
    response = await client.post(
        f"/api/v1/users/{key}/tokens",
        headers=headers,
        json={"name": "presence", "scopes": scopes or ["device.heartbeat"]},
    )
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["data"]["token"]}, UUID(
        response.json()["data"]["id"]
    )


async def read(client, headers, keys):
    return await client.get(VIEW, headers=headers, params=[("device_id", str(key)) for key in keys])


async def facts(engine):
    async with engine.connect() as conn:
        return {
            table.name: [
                tuple(row)
                for row in (await conn.execute(sa.select(table).order_by(table.c.id))).all()
            ]
            for table in (users, devices, security_audit_events)
        }


async def test_heartbeat_only_scope_two_devices_epoch_and_management_invariants(
    presence_http, identity_engine
):
    client, headers, _, _ = await ready(presence_http)
    one = (await create(client, headers, "device_one")).json()["data"]
    two = (await create(client, headers, "device_two")).json()["data"]
    keys = [UUID(two["id"]), UUID(one["id"])]
    before = (await read(client, headers, keys)).json()["data"]
    assert [item["device_id"] for item in before["items"]] == list(map(str, keys))
    assert {item["state"] for item in before["items"]} == {"unreported"}
    machine, _ = await token(client, headers, one["id"])
    old = await facts(identity_engine)
    assert (await client.get("/api/v1/me", headers=machine)).status_code == 403
    assert (await client.post("/api/v1/data-claims", headers=machine, json={})).status_code in {
        403,
        404,
    }
    response = await client.post(HB, headers=machine, json={})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    recent = response.json()["data"]["last_heartbeat_at"]
    assert response.json()["data"]["device_id"] == one["id"]
    assert await facts(identity_engine) == old
    observed = (await read(client, headers, keys)).json()["data"]
    assert [item["state"] for item in observed["items"]] == ["unreported", "online"]
    assert observed["items"][1]["last_heartbeat_at"] == recent
    for status, revision, state in [("disabled", 1, "unknown"), ("active", 2, "unreported")]:
        assert (
            await client.put(
                f"/api/v1/devices/{one['id']}/status",
                headers=headers,
                json={"status": status, "expected_revision": revision},
            )
        ).status_code == 200
        assert (await client.post(HB, headers=machine, json={})).status_code == 401
        value = (await read(client, headers, [keys[1]])).json()["data"]["items"][0]
        assert value["state"] == state and value["last_heartbeat_at"] is None
    replacement, _ = await token(client, headers, one["id"])
    assert (await client.post(HB, headers=replacement, json={})).status_code == 200
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_presence)) == 1
        assert await conn.scalar(sa.select(device_presence.c.auth_epoch)) == 3


async def test_revocation_same_epoch_replacement_and_flag_off_keep_facts(
    presence_http, identity_engine, settings
):
    client, headers, _, app = await ready(presence_http)
    device = (await create(client, headers)).json()["data"]
    machine, key = await token(client, headers, device["id"], ["device.heartbeat", "profile.read"])
    assert (await client.post(HB, headers=machine, json={})).status_code == 200
    assert (
        await client.delete(f"/api/v1/users/{device['id']}/tokens/{key}", headers=headers)
    ).status_code == 200
    assert (await client.post(HB, headers=machine, json={})).status_code == 401
    assert (await read(client, headers, [device["id"]])).json()["data"]["items"][0][
        "state"
    ] == "online"
    replacement, _ = await token(
        client, headers, device["id"], ["device.heartbeat", "profile.read"]
    )
    resources = app.state.resources

    @asynccontextmanager
    async def reuse(_):
        yield resources

    closed = create_app(
        settings.model_copy(update={"device_presence_enabled": False}), resource_factory=reuse
    )
    async with closed.router.lifespan_context(closed):
        async with AsyncClient(
            transport=ASGITransport(closed), base_url="https://platform.example.test"
        ) as other:
            assert (await other.post(HB, headers=replacement, json={})).status_code == 404
            assert (await other.get(VIEW, headers=headers)).status_code == 404
            profile = (await other.get("/api/v1/me", headers=replacement)).json()["data"]
            assert "device.heartbeat" not in profile["actions"]
            assert (
                await other.post(
                    f"/api/v1/users/{device['id']}/tokens",
                    headers=headers,
                    json={"name": "blocked", "scopes": ["device.heartbeat"]},
                )
            ).status_code == 403
    assert (await client.post(HB, headers=replacement, json={})).status_code == 200
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_presence)) == 1
        assert await conn.scalar(sa.select(device_presence.c.auth_epoch)) == 1


async def test_wrong_principals_scopes_missing_device_and_snapshot_current_permissions(
    presence_http, identity_engine
):
    client, headers, case, _ = await ready(presence_http)
    device = (await create(client, headers)).json()["data"]
    machine, _ = await token(client, headers, device["id"], ["profile.read"])
    for value in (headers, machine):
        assert (await client.post(HB, headers=value, json={})).status_code == 403
    assert (await read(client, machine, [device["id"]])).status_code == 403
    assert (await client.post(HB, json={})).status_code == 401
    assert (await read(client, headers, [device["id"], uuid4()])).status_code == 404
    async with identity_engine.begin() as conn:
        role = await conn.scalar(sa.select(roles.c.id).where(roles.c.code == "super_admin"))
        permission = await conn.scalar(
            sa.select(permissions.c.id).where(permissions.c.code == "device.read")
        )
        await conn.execute(
            role_permissions.delete().where(
                role_permissions.c.role_id == role, role_permissions.c.permission_id == permission
            )
        )
    assert (await read(client, headers, [device["id"]])).status_code == 403
    async with identity_engine.begin() as conn:
        await set_role(conn, case, "admin")
    assert (await read(client, headers, [device["id"]])).status_code in {401, 403}
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_presence)) == 0


async def test_pg_and_limiter_failures_do_not_write_or_report_offline(
    presence_http, identity_engine
):
    client, headers, _, _ = await ready(presence_http)
    device = (await create(client, headers)).json()["data"]
    machine, _ = await token(client, headers, device["id"])
    for failure, status in [(SQLAlchemyError(), 503), (TimeoutError(), 503)]:
        with patch.object(SqlPresenceRepository, "heartbeat", AsyncMock(side_effect=failure)):
            assert (await client.post(HB, headers=machine, json={})).status_code == status
    with patch.object(SqlPresenceWork, "commit", AsyncMock(side_effect=SQLAlchemyError())):
        assert (await client.post(HB, headers=machine, json={})).status_code == 503
    with patch.object(SqlPresenceRepository, "snapshot", AsyncMock(side_effect=SQLAlchemyError())):
        assert (await read(client, headers, [device["id"]])).status_code == 503
    from api_platform.application.identity_sessions import (
        AuthenticationLimiterUnavailable,
        AuthenticationRateLimited,
    )

    for failure, status in [
        (AuthenticationLimiterUnavailable(), 503),
        (AuthenticationRateLimited(), 429),
    ]:
        with patch.object(RedisTokenLimiter, "check", AsyncMock(side_effect=failure)):
            response = await client.post(HB, headers=machine, json={})
            assert response.status_code == status
            if status == 429:
                assert response.headers["retry-after"]
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_presence)) == 0


async def app_case(engine, case):
    security = CredentialTokenSecurity()
    target = await new_device(engine, case["user"])
    async with engine.begin() as conn:
        await conn.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == case["session"])
            .values(reauthenticated_at=datetime.now(UTC))
        )
    issued = await issue_token(
        lambda: SqlTokenWork(case["factory"]),
        security,
        actor=ActorReference(case["user"], case["session"]),
        target_id=target,
        name="presence",
        scopes=frozenset({"device.heartbeat"}),
        presence_enabled=True,
    )
    return security, HeartbeatActor(target, security.parse(issued.token))


async def test_parallel_heartbeats_single_row_no_audit_or_management_updates(
    identity_engine, session_case
):
    security, actor = await app_case(identity_engine, session_case)

    def factory():
        return SqlPresenceWork(session_case["factory"])

    old = await facts(identity_engine)
    times = await asyncio.gather(*(heartbeat(factory, security, actor) for _ in range(12)))
    async with identity_engine.connect() as conn:
        row = (await conn.execute(sa.select(device_presence))).mappings().one()
        assert row["device_id"] == actor.user_id and row["last_heartbeat_at"] == max(times)
    assert await facts(identity_engine) == old
    observed = await snapshot(
        factory, ActorReference(session_case["user"], session_case["session"]), [actor.user_id], 180
    )
    assert observed.items[0][1].state == "online"


async def test_max_time_old_epoch_replacement_and_common_snapshot(identity_engine, session_case):
    security, actor = await app_case(identity_engine, session_case)
    other = await new_device(identity_engine, session_case["user"])

    def factory():
        return SqlPresenceWork(session_case["factory"])

    now = datetime.now(UTC)
    async with factory() as work:
        assert await work.presence.heartbeat(
            actor.user_id, 1, now + timedelta(days=1)
        ) == now + timedelta(days=1)
        assert await work.presence.heartbeat(actor.user_id, 1, now) == now + timedelta(days=1)
        await work.commit()
    view = await snapshot(
        factory,
        ActorReference(session_case["user"], session_case["session"]),
        [other, actor.user_id],
        180,
    )
    assert [v.state for _, v in view.items] == ["unreported", "unknown"]
    assert view.items[1][1].reason == "clock_anomaly"
    async with identity_engine.begin() as conn:
        await conn.execute(users.update().where(users.c.id == actor.user_id).values(auth_epoch=2))
    recent = await heartbeat(factory, security, actor)
    assert recent < now + timedelta(days=1)
    async with factory() as work:
        rows = await work.presence.snapshot([actor.user_id, other])
        assert len(rows) == 2 and len({row.checked_at for row in rows}) == 1
        await work.session.execute(
            device_presence.update().values(
                last_heartbeat_at=sa.func.statement_timestamp() - sa.text("interval '181 seconds'")
            )
        )
        await work.commit()
    assert (
        await snapshot(
            factory,
            ActorReference(session_case["user"], session_case["session"]),
            [actor.user_id],
            180,
        )
    ).items[0][1].state == "offline"


@pytest.mark.parametrize("change", ["revoke", "disable"])
async def test_heartbeat_waits_for_credential_or_user_change_then_rejects(
    identity_engine, session_case, change
):
    security, actor = await app_case(identity_engine, session_case)
    started = asyncio.Event()
    original = SqlPresenceRepository.identity

    async def entered(repo, ref):
        started.set()
        return await original(repo, ref)

    async with identity_engine.begin() as conn:
        if change == "revoke":
            await conn.execute(
                api_tokens.update()
                .where(api_tokens.c.id == actor.secret.id)
                .values(revoked_at=datetime.now(UTC))
            )
        else:
            await conn.execute(
                users.update()
                .where(users.c.id == actor.user_id)
                .values(status="disabled", auth_epoch=2)
            )
        with patch.object(SqlPresenceRepository, "identity", entered):
            task = asyncio.create_task(
                heartbeat(lambda: SqlPresenceWork(session_case["factory"]), security, actor)
            )
            await asyncio.wait_for(started.wait(), 3)
            await asyncio.sleep(0.05)
            assert not task.done()
    from api_platform.application.identity_sessions import AuthenticationFailed

    with pytest.raises(AuthenticationFailed):
        await asyncio.wait_for(task, 5)
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_presence)) == 0


@pytest.mark.parametrize("change", ["revoke", "disable"])
async def test_prior_heartbeat_shared_locks_serialize_later_changes(
    identity_engine, session_case, change
):
    security, actor = await app_case(identity_engine, session_case)
    locked, release = asyncio.Event(), asyncio.Event()
    original = SqlPresenceRepository.heartbeat

    async def blocked(repo, *args):
        result = await original(repo, *args)
        locked.set()
        await release.wait()
        return result

    started = asyncio.Event()

    async def update():
        async with identity_engine.begin() as conn:
            started.set()
            if change == "revoke":
                await conn.execute(
                    api_tokens.update()
                    .where(api_tokens.c.id == actor.secret.id)
                    .values(revoked_at=datetime.now(UTC))
                )
            else:
                await conn.execute(
                    users.update()
                    .where(users.c.id == actor.user_id)
                    .values(status="disabled", auth_epoch=2)
                )

    with patch.object(SqlPresenceRepository, "heartbeat", blocked):
        task = asyncio.create_task(
            heartbeat(lambda: SqlPresenceWork(session_case["factory"]), security, actor)
        )
        await asyncio.wait_for(locked.wait(), 3)
        later = asyncio.create_task(update())
        try:
            await asyncio.wait_for(started.wait(), 3)
            await asyncio.sleep(0.05)
            assert not later.done()
        finally:
            release.set()
        await asyncio.wait_for(asyncio.gather(task, later), 5)
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_presence)) == 1
    view = await snapshot(
        lambda: SqlPresenceWork(session_case["factory"]),
        ActorReference(session_case["user"], session_case["session"]),
        [actor.user_id],
        180,
    )
    assert view.items[0][1].state == ("unknown" if change == "disable" else "online")


async def test_cancellation_rolls_back_and_releases_identity_locks(identity_engine, session_case):
    security, actor = await app_case(identity_engine, session_case)
    written = asyncio.Event()
    original = SqlPresenceRepository.heartbeat

    async def cancel(repo, *args):
        await original(repo, *args)
        written.set()
        await asyncio.Event().wait()

    with patch.object(SqlPresenceRepository, "heartbeat", cancel):
        task = asyncio.create_task(
            heartbeat(lambda: SqlPresenceWork(session_case["factory"]), security, actor)
        )
        await asyncio.wait_for(written.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    async with identity_engine.begin() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_presence)) == 0
        await conn.execute(
            sa.select(users.c.id).where(users.c.id == actor.user_id).with_for_update(nowait=True)
        )
    assert await heartbeat(lambda: SqlPresenceWork(session_case["factory"]), security, actor)


@pytest.mark.parametrize("phase", ["before_commit", "after_commit"])
async def test_process_exit_before_after_commit_preserves_only_committed_observation(
    identity_engine, session_case, phase
):
    security, actor = await app_case(identity_engine, session_case)
    old = await facts(identity_engine)
    async with identity_engine.connect() as conn:
        schema = await conn.scalar(sa.text("SELECT current_schema()"))
    context = dict(schema=schema, actor=str(actor.user_id), token=actor.secret.value, phase=phase)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(Path(__file__).with_name("_presence_process_worker.py")),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        output, errors = await asyncio.wait_for(
            process.communicate(json.dumps(context).encode()), 20
        )
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    assert process.returncode == 73 and not errors
    assert output.strip() == ("Presence crash phase: " + phase).encode()
    async with identity_engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(device_presence)) == int(
            phase == "after_commit"
        )
    assert await facts(identity_engine) == old
    assert await heartbeat(lambda: SqlPresenceWork(session_case["factory"]), security, actor)
