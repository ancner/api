"""Task transport rejection and explicit response contracts without services."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from api_platform.application.device_tasks import TaskFact, TaskMachine, TaskView
from api_platform.bootstrap.app import create_app
from api_platform.domain.task_rules import TaskUnavailableError
from api_platform.infrastructure.token_security import CredentialTokenSecurity
from api_platform.presentation.device_tasks import summary


@pytest.fixture
async def task_http(settings):
    config = settings.model_copy(update={"devices_enabled": True, "device_tasks_enabled": True})
    app = create_app(config)
    actor = TaskMachine(uuid4(), CredentialTokenSecurity().new())

    async def run(value):
        return await value

    tasks = SimpleNamespace(preflight=AsyncMock())
    app.state.device_tasks = SimpleNamespace(
        actor=AsyncMock(return_value=actor), tasks=tasks, run=run
    )
    async with AsyncClient(
        transport=ASGITransport(app),
        base_url="https://test.example",
        headers={"Authorization": "Bearer unit-fixture"},
    ) as client:
        yield client, tasks, actor


@pytest.mark.parametrize(
    "method,path,kwargs",
    [
        ("post", "/device-tasks", {"json": {}}),
        (
            "post",
            "/device-tasks",
            {
                "json": {
                    "task_id": str(uuid4()),
                    "device_id": str(uuid4()),
                    "task_type": "work",
                    "task_version": True,
                    "timeout_seconds": 30,
                    "input": {},
                }
            },
        ),
        ("post", "/device-task-pulls", {"json": {"pull_id": str(uuid4()), "extra": 1}}),
        (
            "post",
            "/device-task-pulls",
            {
                "content": '{"pull_id":"x","pull_id":"y"}',
                "headers": {"Content-Type": "application/json"},
            },
        ),
        ("post", "/device-task-pulls?extra=1", {"json": {"pull_id": str(uuid4())}}),
        ("get", "/device-tasks?status=queued&status=running", {}),
        ("get", "/device-tasks?page=+1", {}),
        ("get", "/device-tasks?page_size=20.1", {}),
        ("get", f"/device-tasks/{uuid4()}", {"content": "{}"}),
        ("get", f"/device-tasks/{uuid4()}/payload", {}),
        ("get", f"/device-task-pulls/{uuid4()}?extra=1", {}),
        (
            "post",
            f"/device-tasks/{uuid4()}/reports",
            {
                "json": {
                    "delivery_id": str(uuid4()),
                    "instance_id": None,
                    "report_id": str(uuid4()),
                    "outcome": "rejected",
                    "expected_revision": "2",
                    "result": {},
                }
            },
        ),
    ],
)
async def test_strict_task_inputs_are_bounded_and_private(task_http, method, path, kwargs):
    client, _, _ = task_http
    response = await client.request(method, "/api/v1" + path, **kwargs)
    assert response.status_code == 422
    assert response.json()["data"]["error_code"] == "TASK_INVALID_REQUEST"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"]


async def test_enabled_without_operations_is_task_unavailable(settings):
    app = create_app(
        settings.model_copy(update={"devices_enabled": True, "device_tasks_enabled": True})
    )
    async with AsyncClient(transport=ASGITransport(app), base_url="https://test.example") as client:
        response = await client.get("/api/v1/device-tasks")
    assert response.status_code == 503
    assert response.json()["data"]["error_code"] == "TASK_UNAVAILABLE"


@pytest.mark.parametrize("path", ["/device-tasks", "/device-task-pulls"])
async def test_disabled_routes_have_no_store_api_json_404(settings, path):
    app = create_app(settings)
    async with AsyncClient(transport=ASGITransport(app), base_url="https://test.example") as client:
        response = await client.post("/api/v1" + path, json={})
    assert response.status_code == 404 and response.headers["cache-control"] == "no-store"
    assert response.json()["code"] == 404


async def test_summary_excludes_private_facts_and_derives_unknown():
    now = datetime.now(UTC)
    fact = TaskFact(
        uuid4(),
        uuid4(),
        uuid4(),
        "test_work",
        1,
        30,
        now,
        now,
        status="delivered",
        revision=2,
        delivery_id=uuid4(),
        delivered_at=now,
        delivery_epoch=1,
    )
    result = summary(TaskView(fact, "active", 2, now))
    assert result["observation"] == "result_unknown"
    assert result["observation_reason"] == "identity_changed"
    assert result["requires_manual_review"] is True
    assert (
        not {"delivery_epoch", "review_required", "input", "ciphertext", "key_id", "nonce"}
        & result.keys()
    )


async def test_unavailable_does_not_become_empty_task(task_http):
    client, tasks, _ = task_http
    tasks.page = AsyncMock(side_effect=TaskUnavailableError())
    response = await client.get("/api/v1/device-tasks")
    assert (
        response.status_code == 503 and response.json()["data"]["error_code"] == "TASK_UNAVAILABLE"
    )


async def test_machine_pull_response_excludes_payload_and_preserves_replay_status(task_http):
    from api_platform.application.device_tasks import TaskPull

    client, tasks, _ = task_http
    key = uuid4()
    value = TaskPull(key, "no_task", None, None, datetime.now(UTC))
    tasks.pull = AsyncMock(side_effect=[(value, True), (value, False), (value, False)])
    first = await client.post("/api/v1/device-task-pulls", json={"pull_id": str(key)})
    replay = await client.post("/api/v1/device-task-pulls", json={"pull_id": str(key)})
    read = await client.get("/api/v1/device-task-pulls/" + str(key))
    assert [r.status_code for r in (first, replay, read)] == [201, 200, 200]
    assert first.json()["data"] == replay.json()["data"] == read.json()["data"]
    assert set(first.json()["data"]) == {
        "pull_id",
        "outcome",
        "task_id",
        "delivery_id",
        "created_at",
    }


@pytest.mark.parametrize(
    "constraint,code",
    [
        ("pk_device_tasks", "TASK_ID_CONFLICT"),
        ("uq_device_tasks_instance", "TASK_INSTANCE_CONFLICT"),
        ("uq_device_tasks_report", "TASK_REPORT_CONFLICT"),
        ("uq_device_tasks_inflight", "TASK_STATE_CONFLICT"),
        ("uq_device_task_payloads_nonce", None),
    ],
)
async def test_only_approved_unique_constraints_map_to_public_conflicts(constraint, code):
    from sqlalchemy.exc import IntegrityError

    from api_platform.application.device_tasks import TaskConflict
    from api_platform.bootstrap.task_operations import ComposedTaskOperations

    native = RuntimeError("private driver detail")
    native.constraint_name = constraint
    original = RuntimeError("private driver detail")
    original.sqlstate = "23505"
    original.__cause__ = native

    async def failed():
        raise IntegrityError("private SQL", {}, original)

    with pytest.raises(TaskConflict if code else TaskUnavailableError) as error:
        await ComposedTaskOperations.run(None, failed())
    if code:
        assert error.value.code == code
    assert "private" not in str(error.value)


@pytest.mark.parametrize("state", ["40P01", "40001", "57014"])
async def test_aborted_task_transaction_is_not_automatically_retried(state):
    from sqlalchemy.exc import OperationalError

    from api_platform.bootstrap.task_operations import ComposedTaskOperations

    original = RuntimeError("private driver context")
    original.sqlstate = state
    call = AsyncMock(side_effect=OperationalError("private SQL", {}, original))
    with pytest.raises(TaskUnavailableError):
        await ComposedTaskOperations.run(None, call())
    assert call.await_count == 1


async def test_task_dependency_error_uses_task_contract(task_http):
    from api_platform.application.identity_sessions import AuthenticationLimiterUnavailable

    client, tasks, _ = task_http
    tasks.preflight.side_effect = AuthenticationLimiterUnavailable()
    response = await client.get("/api/v1/device-tasks")
    assert (
        response.status_code == 503 and response.json()["data"]["error_code"] == "TASK_UNAVAILABLE"
    )
