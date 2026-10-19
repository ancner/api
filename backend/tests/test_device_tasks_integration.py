"""ADR-027 on isolated PostgreSQL17: control facts, races and crash boundaries."""

import asyncio
import json
import re
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from pydantic import SecretBytes
from test_device_presence_foundation_integration import new_device
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_session_integration import session_case as session_case

from api_platform.application.device_tasks import (
    TaskConflict,
    TaskHuman,
    TaskMachine,
    TaskNotFound,
    TaskService,
)
from api_platform.application.devices import change_device
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import ActorReference, IdentityForbidden, issue_token
from api_platform.bootstrap.app import create_app
from api_platform.bootstrap.auth_resources import IdentityResources
from api_platform.bootstrap.resources import Resources
from api_platform.bootstrap.task_operations import ComposedTaskOperations
from api_platform.domain.task_rules import TASK_MACHINE_ACTIONS, TaskUnavailableError
from api_platform.infrastructure.data_json import JcsCanonicalizer
from api_platform.infrastructure.device_tasks import SqlTaskRepository, SqlTaskWork
from api_platform.infrastructure.devices import SqlDeviceWork
from api_platform.infrastructure.identity_schema import (
    api_tokens,
    auth_sessions,
    security_audit_events,
    users,
)
from api_platform.infrastructure.identity_tokens import SqlTokenWork
from api_platform.infrastructure.task_crypto import AeadTaskProtector, TaskKeyRing
from api_platform.infrastructure.task_keys import register_task_bindings
from api_platform.infrastructure.task_schema import (
    device_task_payloads,
    device_task_pull_requests,
    device_tasks,
)
from api_platform.infrastructure.token_security import CredentialTokenSecurity

pytestmark = pytest.mark.integration
RING = TaskKeyRing({"task_a": b"T" * 32}, "task_a")


@pytest.fixture
async def task_case(identity_engine, session_case):
    case = session_case
    async with identity_engine.begin() as conn:
        await conn.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == case["session"])
            .values(reauthenticated_at=datetime.now(UTC))
        )
    async with case["factory"]() as session, session.begin():
        await register_task_bindings(session, RING)
    case["engine"] = identity_engine
    case["actor"] = ActorReference(case["user"], case["session"])
    case["device"] = await new_device(identity_engine, case["user"])
    case["other"] = await new_device(identity_engine, case["user"])
    case["protector"] = AeadTaskProtector(RING, JcsCanonicalizer())
    case["service"] = TaskService(
        lambda: SqlTaskWork(case["factory"]),
        CredentialTokenSecurity(),
        case["protector"],
        JcsCanonicalizer(),
    )
    case["machine"], case["token"] = await machine(case, case["device"])
    return case


async def machine(case, device, scopes=TASK_MACHINE_ACTIONS):
    token = await issue_token(
        lambda: SqlTokenWork(case["factory"]),
        CredentialTokenSecurity(),
        actor=case["actor"],
        target_id=device,
        name="task fixture",
        scopes=scopes,
        tasks_enabled=True,
    )
    return TaskMachine(device, CredentialTokenSecurity().parse(token.token)), token


async def create(case, device=None, **changes):
    arguments = dict(
        actor=case["actor"],
        key=uuid4(),
        device=device or case["device"],
        task_type="test_work",
        version=1,
        timeout_seconds=30,
        value={"synthetic_secret": "unit-only"},
        request_id="fixture",
    )
    arguments.update(changes)
    return await case["service"].create(**arguments)


async def running(case):
    value = await create(case)
    pull, _ = await case["service"].pull(case["machine"], uuid4(), "fixture")
    started = await case["service"].start(
        case["machine"], value.fact.id, pull.delivery_id, uuid4(), 2, "fixture"
    )
    return started


async def report(case, task, **changes):
    arguments = dict(
        actor=case["machine"],
        key=task.fact.id,
        delivery=task.fact.delivery_id,
        instance=task.fact.instance_id,
        report=uuid4(),
        outcome="succeeded",
        expected=task.fact.revision,
        value={"result": "synthetic"},
        request_id="fixture",
    )
    arguments.update(changes)
    return await case["service"].report(**arguments)


async def counts(case):
    async with case["engine"].connect() as conn:
        return [
            await conn.scalar(sa.select(sa.func.count()).select_from(table))
            for table in (
                device_tasks,
                device_task_payloads,
                device_task_pull_requests,
                security_audit_events,
            )
        ]


async def expire(case, key, *, future=False):
    base = datetime.now(UTC) + (timedelta(seconds=60) if future else -timedelta(seconds=40))
    async with case["engine"].begin() as conn:
        await conn.execute(
            device_tasks.update()
            .where(device_tasks.c.id == key)
            .values(
                created_at=base - timedelta(seconds=1),
                delivered_at=base,
                started_at=base,
                updated_at=base,
            )
        )


async def test_full_control_same_epoch_token_replacement_and_permanent_pull_replay(task_case):
    c = task_case
    s = c["service"]
    empty_id = uuid4()
    empty, _ = await s.pull(c["machine"], empty_id, "fixture")
    assert empty.outcome == "no_task"
    value = await create(c)
    with pytest.raises(TaskConflict, match="TASK_ID_CONFLICT"):
        await create(c, key=value.fact.id)
    assert (await s.pull(c["machine"], empty_id, "fixture")) == (empty, False)
    pull_id = uuid4()
    pulled, new = await s.pull(c["machine"], pull_id, "fixture")
    assert new and pulled.task_id == value.fact.id
    assert await s.payload(c["machine"], value.fact.id, "input", "fixture") == {
        "synthetic_secret": "unit-only"
    }
    replacement, _ = await machine(c, c["device"])
    instance = uuid4()
    started = await s.start(replacement, value.fact.id, pulled.delivery_id, instance, 2, "fixture")
    old = await counts(c)
    replay = await s.start(replacement, value.fact.id, pulled.delivery_id, instance, 2, "fixture")
    assert replay.fact == started.fact and await counts(c) == old
    report_id = uuid4()
    finished = await report(c, started, actor=replacement, report=report_id)
    assert finished.fact.status == "succeeded" and finished.fact.revision == 4
    old = await counts(c)
    assert (await report(c, started, actor=replacement, report=report_id)).fact == finished.fact
    assert await counts(c) == old
    second = await create(c)
    assert await s.pull(replacement, pull_id, "fixture") == (pulled, False)
    assert (await s.get(c["actor"], second.fact.id)).fact.status == "queued"
    rows, total = await s.page(c["actor"], c["device"], 99, 20, None)
    assert rows == [] and total == 2
    rows, total = await s.page(replacement, None, 1, 20, None)
    assert total == 2 and len({row.checked_at for row in rows}) == 1
    assert rows[0].fact.id == second.fact.id


@pytest.mark.parametrize("same_id", [False, True])
async def test_multiple_tokens_share_one_delivery_and_one_permanent_ledger(task_case, same_id):
    c = task_case
    s = c["service"]
    await create(c)
    await create(c)
    other, _ = await machine(c, c["device"])
    key = uuid4()
    results = await asyncio.gather(
        *(
            s.pull(c["machine"] if index % 2 else other, key if same_id else uuid4(), "fixture")
            for index in range(12)
        )
    )
    assert len({item[0].task_id for item in results}) == 1
    assert sum(item[1] for item in results) == (1 if same_id else 12)
    assert sum(item[0].outcome == "delivered" for item in results) == (12 if same_id else 1)
    async with c["engine"].connect() as conn:
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(device_tasks)
                .where(device_tasks.c.status == "delivered")
            )
            == 1
        )
        assert await conn.scalar(
            sa.select(sa.func.count()).select_from(device_task_pull_requests)
        ) == (1 if same_id else 12)


async def test_two_devices_have_independent_jobs_and_no_cross_read_or_pull_reference(task_case):
    c = task_case
    one, two = await create(c), await create(c, c["other"])
    other, _ = await machine(c, c["other"])
    pulls = await asyncio.gather(
        c["service"].pull(c["machine"], uuid4(), "fixture"),
        c["service"].pull(other, uuid4(), "fixture"),
    )
    assert {item[0].task_id for item in pulls} == {one.fact.id, two.fact.id}
    with pytest.raises(TaskNotFound):
        await c["service"].get(other, one.fact.id)
    with pytest.raises(TaskNotFound):
        await c["service"].pull(other, pulls[0][0].pull_id, "fixture", read=True)


@pytest.mark.parametrize("same_instance", [True, False])
async def test_start_race_accepts_one_instance_and_never_extends_delivery(task_case, same_instance):
    c = task_case
    value = await create(c)
    pulled, _ = await c["service"].pull(c["machine"], uuid4(), "fixture")
    instance = uuid4()
    results = await asyncio.gather(
        *(
            c["service"].start(
                c["machine"],
                value.fact.id,
                pulled.delivery_id,
                instance if same_instance else uuid4(),
                2,
                "fixture",
            )
            for _ in range(8)
        ),
        return_exceptions=True,
    )
    accepted = [item for item in results if not isinstance(item, BaseException)]
    assert len(accepted) == (8 if same_instance else 1)
    assert all(
        isinstance(item, TaskConflict) for item in results if isinstance(item, BaseException)
    )
    assert len({item.fact.instance_id for item in accepted}) == 1
    assert {item.fact.revision for item in accepted} == {3}
    assert (await c["service"].get(c["actor"], value.fact.id)).fact.revision == 3


async def test_concurrent_exact_reports_are_read_only_replays_and_conflicts_cannot_overwrite(
    task_case,
):
    c = task_case
    value = await running(c)
    key = uuid4()
    results = await asyncio.gather(*(report(c, value, report=key) for _ in range(8)))
    assert {item.fact.status for item in results} == {"succeeded"}
    assert {item.fact.revision for item in results} == {4}
    before = await counts(c)
    for changes in (
        {"report": key, "value": {"result": "changed"}},
        {"report": uuid4()},
        {"report": key, "outcome": "failed"},
    ):
        with pytest.raises(TaskConflict):
            await report(c, value, **changes)
    assert await counts(c) == before
    async with c["engine"].connect() as conn:
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "task.report")
            )
            == 1
        )


@pytest.mark.parametrize("reason", ["deadline", "epoch"])
async def test_unknown_reports_keep_slot_until_attested_manual_close(task_case, reason):
    c = task_case
    value = await running(c)
    await create(c)
    if reason == "deadline":
        await expire(c, value.fact.id)
    else:
        for state, expected in [("disabled", 1), ("active", 2)]:
            await change_device(
                lambda: SqlDeviceWork(c["factory"]),
                c["actor"],
                c["device"],
                expected,
                state,
                status=True,
                request_id="fixture",
            )
        with pytest.raises(AuthenticationFailed):
            await c["service"].get(c["machine"], value.fact.id)
        c["machine"], c["token"] = await machine(c, c["device"])
    result = await report(c, value)
    assert result.fact.status == "running" and result.observation().requires_manual_review
    assert result.fact.report_id and result.fact.review_required
    pulled, _ = await c["service"].pull(c["machine"], uuid4(), "fixture")
    assert pulled.outcome == "review_required" and pulled.task_id == value.fact.id
    evidence = {"checked": "execution stopped"}
    closed = await c["service"].close(
        c["actor"],
        value.fact.id,
        result.fact.revision,
        "fixture",
        resolution="confirmed_success",
        stopped=True,
        evidence=evidence,
    )
    assert closed.fact.status == "reconciled" and closed.fact.report_id == result.fact.report_id
    assert not closed.observation().requires_manual_review
    assert (
        await c["service"].payload(c["actor"], value.fact.id, "reconciliation", "fixture")
    ) == evidence
    with pytest.raises(IdentityForbidden):
        await c["service"].payload(c["machine"], value.fact.id, "reconciliation", "fixture")
    assert (await c["service"].pull(c["machine"], uuid4(), "fixture"))[0].task_id != value.fact.id


async def test_old_epoch_delivery_cannot_start_and_unreported_unknown_can_be_closed(task_case):
    c = task_case
    value = await create(c)
    pulled, _ = await c["service"].pull(c["machine"], uuid4(), "fixture")
    async with c["engine"].begin() as conn:
        await conn.execute(users.update().where(users.c.id == c["device"]).values(auth_epoch=2))
    with pytest.raises(TaskConflict, match="TASK_STATE_CONFLICT"):
        await c["service"].start(
            c["machine"], value.fact.id, pulled.delivery_id, uuid4(), 2, "fixture"
        )
    closed = await c["service"].close(
        c["actor"],
        value.fact.id,
        2,
        "fixture",
        resolution="stopped_unknown",
        stopped=True,
        evidence={"checked": True},
    )
    assert closed.fact.status == "reconciled" and closed.fact.report_id is None


async def test_rejected_before_start_is_failed_and_terminal_start_is_not_execution_permission(
    task_case,
):
    c = task_case
    value = await create(c)
    await c["service"].pull(c["machine"], uuid4(), "fixture")
    delivered = await c["service"].get(c["machine"], value.fact.id)
    done = await report(c, delivered, outcome="rejected", instance=None)
    assert done.fact.status == "failed" and done.fact.report_outcome == "rejected"
    assert done.fact.instance_id is None
    with pytest.raises(TaskConflict):
        await c["service"].start(
            c["machine"], value.fact.id, done.fact.delivery_id, uuid4(), 2, "fixture"
        )


async def test_cancel_vs_pull_and_reconcile_vs_report_are_serialized(task_case):
    c = task_case
    value = await create(c)
    results = await asyncio.gather(
        c["service"].close(c["actor"], value.fact.id, 1, "fixture"),
        c["service"].pull(c["machine"], uuid4(), "fixture"),
        return_exceptions=True,
    )
    current = await c["service"].get(c["actor"], value.fact.id)
    assert current.fact.status in {"cancelled", "delivered"}
    assert not any(
        isinstance(item, Exception) and not isinstance(item, TaskConflict) for item in results
    )
    if current.fact.status == "delivered":
        await c["service"].close(
            c["actor"],
            value.fact.id,
            2,
            "fixture",
            resolution="stopped_unknown",
            stopped=True,
            evidence={"stopped": True},
        )
    value = await running(c)
    results = await asyncio.gather(
        report(c, value),
        c["service"].close(
            c["actor"],
            value.fact.id,
            3,
            "fixture",
            resolution="stopped_unknown",
            stopped=True,
            evidence={"stopped": True},
        ),
        return_exceptions=True,
    )
    final = await c["service"].get(c["actor"], value.fact.id)
    assert final.fact.status in {"succeeded", "reconciled"}
    assert sum(not isinstance(item, BaseException) for item in results) == 1


@pytest.mark.parametrize("failure", ["audit", "commit", "cancel"])
async def test_failed_or_cancelled_writes_leave_no_task_or_payload(task_case, monkeypatch, failure):
    c = task_case
    before = await counts(c)
    if failure == "audit":
        monkeypatch.setattr(
            SqlTaskRepository, "audit", AsyncMock(side_effect=TaskUnavailableError())
        )
    else:
        monkeypatch.setattr(
            SqlTaskWork,
            "commit",
            AsyncMock(
                side_effect=asyncio.CancelledError()
                if failure == "cancel"
                else TaskUnavailableError()
            ),
        )
    with pytest.raises(asyncio.CancelledError if failure == "cancel" else TaskUnavailableError):
        await create(c)
    assert await counts(c) == before


@pytest.mark.parametrize("mode", ["clock", "revision", "nonce"])
async def test_clock_revision_exhaustion_and_nonce_failure_do_not_release_running_task(
    task_case, monkeypatch, mode
):
    c = task_case
    value = await running(c)
    expected = 3
    if mode == "clock":
        await expire(c, value.fact.id, future=True)
    elif mode == "revision":
        expected = 2147483647
        async with c["engine"].begin() as conn:
            await conn.execute(
                device_tasks.update()
                .where(device_tasks.c.id == value.fact.id)
                .values(revision=expected)
            )
    else:
        async with c["engine"].connect() as conn:
            nonce = await conn.scalar(
                sa.select(device_task_payloads.c.nonce).where(
                    device_task_payloads.c.task_id == value.fact.id
                )
            )
        monkeypatch.setattr(
            "api_platform.infrastructure.task_crypto.secrets.token_bytes", lambda size: nonce
        )
    before = await counts(c)
    with pytest.raises(
        TaskConflict if mode == "revision" else (TaskUnavailableError, sa.exc.IntegrityError)
    ):
        await report(c, value, expected=expected)
    assert await counts(c) == before
    assert (await c["service"].get(c["actor"], value.fact.id)).fact.status == "running"


@pytest.mark.parametrize("change", ["revoke", "disable", "scope", "session", "expiry"])
async def test_current_authority_rechecked_after_lock_free_payload_decryption(task_case, change):
    c = task_case
    value = await running(c)
    gate = {"armed": False}
    original = c["service"].decrypt

    def decrypt(*args):
        result = original(*args)
        gate["armed"] = True
        return result

    c["service"].decrypt = decrypt

    class InterleavedWork(SqlTaskWork):
        async def __aenter__(self):
            if gate["armed"]:
                gate["armed"] = False
                async with c["engine"].begin() as conn:
                    if change == "revoke":
                        await conn.execute(
                            api_tokens.update()
                            .where(api_tokens.c.id == c["token"].metadata.id)
                            .values(revoked_at=datetime.now(UTC))
                        )
                    elif change == "disable":
                        await conn.execute(
                            users.update()
                            .where(users.c.id == c["device"])
                            .values(status="disabled")
                        )
                    elif change == "scope":
                        from api_platform.infrastructure.identity_schema import (
                            api_token_permissions,
                            permissions,
                        )

                        permission = sa.select(permissions.c.id).where(
                            permissions.c.code == "task.payload.read"
                        )
                        await conn.execute(
                            api_token_permissions.delete().where(
                                api_token_permissions.c.token_id == c["token"].metadata.id,
                                api_token_permissions.c.permission_id.in_(permission),
                            )
                        )
                    elif change == "session":
                        await conn.execute(
                            auth_sessions.update()
                            .where(auth_sessions.c.id == c["session"])
                            .values(revoked_at=datetime.now(UTC), revocation_reason="task_fixture")
                        )
            return await super().__aenter__()

    c["service"].factory = lambda: InterleavedWork(c["factory"])
    actor = c["actor"] if change == "session" else c["machine"]
    if change == "expiry":
        actor = TaskHuman(c["user"], c["session"], datetime.now(UTC) - timedelta(seconds=1))
    before = await counts(c)
    with pytest.raises((AuthenticationFailed, IdentityForbidden)):
        await c["service"].payload(actor, value.fact.id, "input", "fixture")
    assert await counts(c) == before


async def test_machine_scopes_and_human_reauthentication_are_independent(task_case):
    c = task_case
    value = await create(c)
    with pytest.raises(TaskNotFound):
        await c["service"].payload(c["machine"], value.fact.id, "input", "fixture")
    reader, _ = await machine(c, c["device"], frozenset({"task.read"}))
    for operation in (
        c["service"].pull(reader, uuid4(), "fixture"),
        c["service"].payload(reader, value.fact.id, "input", "fixture"),
    ):
        with pytest.raises(IdentityForbidden):
            await operation
    async with c["engine"].begin() as conn:
        await conn.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == c["session"])
            .values(reauthenticated_at=datetime.now(UTC) - timedelta(minutes=6))
        )
    assert (await c["service"].get(c["actor"], value.fact.id)).fact.id == value.fact.id
    with pytest.raises(IdentityForbidden):
        await c["service"].payload(c["actor"], value.fact.id, "input", "fixture")


async def test_real_http_task_only_token_independent_raw_scope_and_all_ten_operations(
    task_case, settings, signer, request
):
    from machine_contract_support import register_contract_token

    c = task_case
    _, read_token = await machine(c, c["device"], frozenset({"task.read"}))
    _, no_read_token = await machine(c, c["device"], TASK_MACHINE_ACTIONS - {"task.read"})
    for issued in (c["token"], read_token, no_read_token):
        register_contract_token(request.config, issued.token, issued.metadata.scopes)
    identity = IdentityResources(
        signer, Mock(), SecretBytes(b"k" * 32), ("https://tasks.example.test",), False, "fixture"
    )

    @asynccontextmanager
    async def resources(_):
        yield Resources(c["factory"], Mock(), identity, tasks=c["protector"])

    app = create_app(
        settings.model_copy(update={"devices_enabled": True, "device_tasks_enabled": True}),
        resource_factory=resources,
    )
    human = {"Authorization": "Bearer " + signer.issue(c["user"], c["session"])}
    machine_headers = {"Authorization": "Bearer " + c["token"].token}
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app), base_url="https://tasks.example.test") as client,
    ):
        # This fixture isolates task authorization. Real limiter behavior has separate tests.
        app.state.device_tasks.auth._token_limiter = Mock(check=AsyncMock())
        key = uuid4()
        created = await client.post(
            "/api/v1/device-tasks",
            headers=human,
            json=dict(
                task_id=str(key),
                device_id=str(c["device"]),
                task_type="test_work",
                task_version=1,
                timeout_seconds=30,
                input={"synthetic": "only"},
            ),
        )
        assert created.status_code == 201
        read_headers = {"Authorization": "Bearer " + read_token.token}
        no_read_headers = {"Authorization": "Bearer " + no_read_token.token}
        for path in (
            "/api/v1/device-tasks",
            f"/api/v1/device-tasks/{key}",
            f"/api/v1/device-tasks/{key}/payload?kind=input",
        ):
            assert (await client.get(path, headers=no_read_headers)).status_code == 403
        assert (await client.get("/api/v1/me", headers=machine_headers)).status_code == 403
        page = await client.get("/api/v1/device-tasks", headers=machine_headers)
        assert page.status_code == 200 and page.json()["data"]["total"] == 1
        pull_id = uuid4()
        for limited in (read_headers, no_read_headers):
            assert (
                await client.post(
                    "/api/v1/device-task-pulls", headers=limited, json={"pull_id": str(pull_id)}
                )
            ).status_code == 403
        pulled = await client.post(
            "/api/v1/device-task-pulls", headers=machine_headers, json={"pull_id": str(pull_id)}
        )
        assert pulled.status_code == 201
        assert (
            await client.post(
                "/api/v1/device-task-pulls", headers=machine_headers, json={"pull_id": str(pull_id)}
            )
        ).status_code == 200
        assert (
            await client.get("/api/v1/device-task-pulls/" + str(pull_id), headers=no_read_headers)
        ).status_code == 403
        assert (
            await client.get("/api/v1/device-task-pulls/" + str(pull_id), headers=machine_headers)
        ).json()["data"] == pulled.json()["data"]
        assert (
            await client.get(
                f"/api/v1/device-tasks/{key}/payload?kind=input", headers=machine_headers
            )
        ).json()["data"]["payload"] == {"synthetic": "only"}
        assert (
            await client.get(f"/api/v1/device-tasks/{key}/payload?kind=input", headers=read_headers)
        ).status_code == 403
        instance = uuid4()
        delivery = pulled.json()["data"]["delivery_id"]
        start_body = dict(delivery_id=delivery, instance_id=str(instance), expected_revision=2)
        for limited in (read_headers, no_read_headers):
            assert (
                await client.post(
                    f"/api/v1/device-tasks/{key}/starts", headers=limited, json=start_body
                )
            ).status_code == 403
        started = await client.post(
            f"/api/v1/device-tasks/{key}/starts",
            headers=machine_headers,
            json=start_body,
        )
        assert started.status_code == 200
        report_body = dict(
            delivery_id=delivery,
            instance_id=str(instance),
            report_id=str(uuid4()),
            outcome="succeeded",
            expected_revision=3,
            result={},
        )
        for limited in (read_headers, no_read_headers):
            assert (
                await client.post(
                    f"/api/v1/device-tasks/{key}/reports", headers=limited, json=report_body
                )
            ).status_code == 403
        reported = await client.post(
            f"/api/v1/device-tasks/{key}/reports",
            headers=machine_headers,
            json=report_body,
        )
        assert reported.status_code == 200 and reported.json()["data"]["status"] == "succeeded"
        assert (
            await client.post(
                f"/api/v1/device-tasks/{key}/reports", headers=machine_headers, json=report_body
            )
        ).status_code == 200
        assert (
            await client.get(f"/api/v1/device-tasks/{key}", headers=machine_headers)
        ).status_code == 200
        assert (
            await client.get(
                f"/api/v1/device-tasks/{key}/payload?kind=result", headers=machine_headers
            )
        ).status_code == 200
        detail = await client.get(f"/api/v1/device-tasks/{key}", headers=human)
        assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
        fresh = await create(c)
        cancelled = await client.post(
            f"/api/v1/device-tasks/{fresh.fact.id}/cancellations",
            headers=human,
            json={"expected_revision": 1},
        )
        assert cancelled.status_code == 200
        pending = await running(c)
        closed = await client.post(
            f"/api/v1/device-tasks/{pending.fact.id}/reconciliations",
            headers=human,
            json=dict(
                expected_revision=3,
                execution_stopped=True,
                resolution="stopped_unknown",
                evidence={"checked": True},
            ),
        )
        assert closed.status_code == 200 and closed.json()["data"]["status"] == "reconciled"
        assert (
            await client.post(
                "/api/v1/device-tasks",
                headers=machine_headers,
                json=dict(
                    task_id=str(uuid4()),
                    device_id=str(c["device"]),
                    task_type="test_work",
                    task_version=1,
                    timeout_seconds=30,
                    input={},
                ),
            )
        ).status_code == 403


@pytest.mark.parametrize("operation", ["pull", "start", "report"])
@pytest.mark.parametrize("phase", ["before_commit", "after_commit"])
async def test_real_process_exit_preserves_only_committed_task_facts_and_original_ids(
    task_case, operation, phase
):
    c = task_case
    s = c["service"]
    value = await create(c)
    pull_id, instance, report_id = uuid4(), uuid4(), uuid4()
    delivery = uuid4()
    if operation != "pull":
        pulled, _ = await s.pull(c["machine"], pull_id, "fixture")
        delivery = pulled.delivery_id
        if operation == "report":
            await s.start(c["machine"], value.fact.id, delivery, instance, 2, "fixture")
    before = await counts(c)
    async with c["engine"].connect() as conn:
        schema = await conn.scalar(sa.text("SELECT current_schema()"))
    assert re.fullmatch(r"test_identity_[0-9a-f]{32}", schema)
    context = dict(
        schema=schema,
        device=str(c["device"]),
        token=c["token"].token,
        phase=phase,
        operation=operation,
        task=str(value.fact.id),
        delivery=str(delivery),
        instance=str(instance),
        report=str(report_id),
        pull=str(pull_id),
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(Path(__file__).with_name("_task_process_worker.py")),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        output, errors = await asyncio.wait_for(
            process.communicate(json.dumps(context).encode()), 25
        )
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    assert process.returncode == 73 and not errors
    assert output.strip() == ("Task crash phase: " + phase).encode()
    if phase == "before_commit":
        assert await counts(c) == before
    if operation == "pull":
        recovered, new = await s.pull(c["machine"], pull_id, "fixture")
        assert new == (phase == "before_commit") and recovered.task_id == value.fact.id
        after = await counts(c)
        assert await s.pull(c["machine"], pull_id, "fixture") == (recovered, False)
        assert await counts(c) == after
    elif operation == "start":
        recovered = await s.start(c["machine"], value.fact.id, delivery, instance, 2, "fixture")
        assert recovered.fact.status == "running" and recovered.fact.revision == 3
    else:
        old = await s.get(c["machine"], value.fact.id)
        assert old.fact.status == ("running" if phase == "before_commit" else "succeeded")
        recovered = await report(
            c, replace(old, fact=replace(old.fact, revision=3)), report=report_id
        )
        assert recovered.fact.status == "succeeded" and recovered.fact.revision == 4


@pytest.mark.parametrize("change", ["disable", "revoke"])
async def test_task_lock_before_credential_change_commits_first_then_new_requests_fail(
    task_case, monkeypatch, change
):
    from api_platform.application.identity_tokens import revoke_token

    c = task_case
    await create(c)
    reached, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = SqlTaskRepository.audit

    async def held(repo, *args):
        await original(repo, *args)
        reached.set()
        await release.wait()

    async def update():
        attempted.set()
        if change == "disable":
            await change_device(
                lambda: SqlDeviceWork(c["factory"]),
                c["actor"],
                c["device"],
                1,
                "disabled",
                status=True,
                request_id="fixture",
            )
        else:
            await revoke_token(
                lambda: SqlTokenWork(c["factory"]),
                actor=c["actor"],
                target_id=c["device"],
                token_id=c["token"].metadata.id,
            )

    monkeypatch.setattr(SqlTaskRepository, "audit", held)
    pull = asyncio.create_task(c["service"].pull(c["machine"], uuid4(), "fixture"))
    await asyncio.wait_for(reached.wait(), 3)
    later = asyncio.create_task(update())
    try:
        await asyncio.wait_for(attempted.wait(), 3)
        await asyncio.sleep(0.05)
        assert not later.done()
    finally:
        release.set()
    await asyncio.wait_for(asyncio.gather(pull, later), 5)
    with pytest.raises(AuthenticationFailed):
        await c["service"].pull(c["machine"], uuid4(), "fixture")
    async with c["engine"].connect() as conn:
        assert (
            await conn.scalar(
                sa.select(sa.func.count())
                .select_from(device_tasks)
                .where(device_tasks.c.status == "delivered")
            )
            == 1
        )


@pytest.mark.parametrize("change", ["disable", "revoke"])
async def test_prior_uncommitted_credential_change_blocks_task_then_rejects_it(task_case, change):
    c = task_case
    await create(c)
    task = None
    before = await counts(c)
    try:
        async with c["engine"].begin() as conn:
            table = users if change == "disable" else api_tokens
            key = c["device"] if change == "disable" else c["token"].metadata.id
            values = (
                {"status": "disabled"} if change == "disable" else {"revoked_at": datetime.now(UTC)}
            )
            await conn.execute(table.update().where(table.c.id == key).values(**values))
            task = asyncio.create_task(c["service"].pull(c["machine"], uuid4(), "fixture"))
            await asyncio.sleep(0.05)
            assert not task.done()
        with pytest.raises(AuthenticationFailed):
            await asyncio.wait_for(task, 5)
        assert await counts(c) == before
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_terminated_own_database_connection_rolls_back_and_is_not_empty_success(task_case):
    c = task_case
    before = await counts(c)

    class TerminatedWork(SqlTaskWork):
        async def commit(self):
            pid = await self.session.scalar(sa.select(sa.func.pg_backend_pid()))
            async with c["engine"].begin() as conn:
                assert await conn.scalar(sa.select(sa.func.pg_terminate_backend(pid)))
            await super().commit()

    c["service"].factory = lambda: TerminatedWork(c["factory"])
    operation = create(c)
    with pytest.raises(TaskUnavailableError):
        await ComposedTaskOperations.run(None, operation)
    assert await counts(c) == before


async def test_two_independent_processes_compete_for_one_device_slot(task_case):
    c = task_case
    await create(c)
    await create(c)
    async with c["engine"].connect() as conn:
        schema = await conn.scalar(sa.text("SELECT current_schema()"))
    processes = []
    communications = []
    try:
        async with c["engine"].begin() as blocker:
            from api_platform.infrastructure.identity_schema import devices

            await blocker.execute(
                sa.select(devices.c.id).where(devices.c.id == c["device"]).with_for_update()
            )
            for _ in range(2):
                value = dict(
                    schema=schema,
                    device=str(c["device"]),
                    token=c["token"].token,
                    phase="after_commit",
                    operation="pull",
                    task=str(uuid4()),
                    delivery=str(uuid4()),
                    instance=str(uuid4()),
                    report=str(uuid4()),
                    pull=str(uuid4()),
                )
                process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    str(Path(__file__).with_name("_task_process_worker.py")),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                processes.append(process)
                communications.append(
                    asyncio.create_task(process.communicate(json.dumps(value).encode()))
                )

            async def both_waiting():
                while True:
                    async with c["engine"].connect() as conn:
                        count = await conn.scalar(
                            sa.text(
                                "SELECT count(*) FROM pg_stat_activity "
                                "WHERE application_name=:name AND wait_event_type='Lock'"
                            ),
                            {"name": "task_protocol_" + schema[-12:]},
                        )
                    if count == 2:
                        return
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(both_waiting(), 10)
        results = await asyncio.wait_for(asyncio.gather(*communications), 10)
        assert all(p.returncode == 73 for p in processes)
        assert all(
            output.strip() == b"Task crash phase: after_commit" and not errors
            for output, errors in results
        )
        async with c["engine"].connect() as conn:
            assert (
                await conn.scalar(
                    sa.select(sa.func.count())
                    .select_from(device_tasks)
                    .where(device_tasks.c.status == "delivered")
                )
                == 1
            )
            rows = (await conn.execute(sa.select(device_task_pull_requests))).mappings().all()
            assert len(rows) == 2 and {row["outcome"] for row in rows} == {"delivered", "existing"}
            assert len({row["task_id"] for row in rows}) == 1
    finally:
        for process in processes:
            if process.returncode is None:
                process.kill()
            await process.wait()
        await asyncio.gather(*communications, return_exceptions=True)


async def test_late_rejected_report_cannot_release_an_unstarted_delivery(task_case):
    c = task_case
    value = await create(c)
    await c["service"].pull(c["machine"], uuid4(), "fixture")
    base = datetime.now(UTC) - timedelta(seconds=40)
    async with c["engine"].begin() as conn:
        await conn.execute(
            device_tasks.update()
            .where(device_tasks.c.id == value.fact.id)
            .values(created_at=base - timedelta(seconds=1), delivered_at=base, updated_at=base)
        )
    delivered = await c["service"].get(c["machine"], value.fact.id)
    before = await counts(c)
    with pytest.raises(TaskConflict, match="TASK_STATE_CONFLICT"):
        await report(c, delivered, outcome="rejected", instance=None)
    assert await counts(c) == before
    assert (await c["service"].pull(c["machine"], uuid4(), "fixture"))[
        0
    ].outcome == "review_required"


@pytest.mark.parametrize("change", [{"stopped": False}, {"evidence": {}}, {"resolution": "retry"}])
async def test_manual_close_requires_stopped_attestation_and_nonempty_evidence(task_case, change):
    from api_platform.domain.task_rules import TaskValidationError

    c = task_case
    value = await running(c)
    arguments = (
        dict(resolution="stopped_unknown", stopped=True, evidence={"checked": True}) | change
    )
    before = await counts(c)
    with pytest.raises(TaskValidationError):
        await c["service"].close(c["actor"], value.fact.id, 3, "fixture", **arguments)
    assert await counts(c) == before


@pytest.mark.parametrize("mismatch", [False, True])
async def test_startup_task_binding_check_is_read_only_and_rejects_wrong_material(
    task_case, settings, monkeypatch, mismatch
):
    import base64

    from api_platform.bootstrap import auth_resources
    from api_platform.infrastructure.data_schema import data_key_bindings

    c = task_case

    @asynccontextmanager
    async def identity(_):
        yield Mock()

    @asynccontextmanager
    async def infrastructure(_):
        yield Resources(c["factory"], Mock())

    monkeypatch.setattr(auth_resources, "AuthSettings", lambda **kwargs: Mock())
    monkeypatch.setattr(auth_resources, "open_identity_resources", identity)
    monkeypatch.setattr(auth_resources, "open_resources", infrastructure)
    monkeypatch.setenv(
        "API_TASK_ENCRYPTION_KEYS",
        json.dumps({"task_a": base64.b64encode((b"X" if mismatch else b"T") * 32).decode()}),
    )
    monkeypatch.setenv("API_TASK_ACTIVE_ENCRYPTION_KEY_ID", "task_a")
    async with c["engine"].connect() as conn:
        before = [tuple(row) for row in (await conn.execute(sa.select(data_key_bindings))).all()]
    config = settings.model_copy(update={"devices_enabled": True, "device_tasks_enabled": True})
    if mismatch:
        with pytest.raises(TaskUnavailableError):
            async with auth_resources.open_app_resources(config):
                pytest.fail("Mismatched binding must not yield resources")
    else:
        async with auth_resources.open_app_resources(config) as resources:
            assert resources.tasks is not None and resources.data is None
    async with c["engine"].connect() as conn:
        assert [
            tuple(row) for row in (await conn.execute(sa.select(data_key_bindings))).all()
        ] == before


async def test_device_lock_timeout_is_unavailable_and_not_an_empty_pull(task_case):
    from api_platform.infrastructure.identity_schema import devices

    c = task_case
    await create(c)
    before = await counts(c)
    async with c["engine"].begin() as blocker:
        await blocker.execute(
            sa.select(devices.c.id).where(devices.c.id == c["device"]).with_for_update()
        )
        with pytest.raises(TaskUnavailableError):
            await ComposedTaskOperations.run(
                None, c["service"].pull(c["machine"], uuid4(), "fixture")
            )
    assert await counts(c) == before
    assert (await c["service"].pull(c["machine"], uuid4(), "fixture"))[0].outcome == "delivered"
