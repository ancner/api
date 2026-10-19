"""Ten strict task contracts; application services own all authorization and transitions."""

from collections.abc import Awaitable
from dataclasses import asdict
from datetime import datetime
from typing import Any, Protocol, TypeVar, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field
from starlette.responses import JSONResponse

from api_platform.application.device_tasks import TaskActor, TaskPull, TaskService, TaskView
from api_platform.domain.task_rules import TaskUnavailableError, TaskValidationError
from api_platform.presentation.auth import EmptyBody, bearer, body, success
from api_platform.presentation.identity import json_source

router = APIRouter(prefix="/api/v1")
T = TypeVar("T")


class TaskOperations(Protocol):
    tasks: TaskService

    async def actor(self, bearer: str) -> TaskActor: ...
    async def run(self, operation: Awaitable[T]) -> T: ...


class CreateTask(EmptyBody):
    task_id: str
    device_id: str
    task_type: str
    task_version: int
    timeout_seconds: int
    input: dict[str, Any] = Field(repr=False)


class ExpectedRevision(EmptyBody):
    expected_revision: int


class ReconcileTask(ExpectedRevision):
    execution_stopped: bool
    resolution: str
    evidence: dict[str, Any] = Field(repr=False)


class PullTask(EmptyBody):
    pull_id: str


class StartTask(ExpectedRevision):
    delivery_id: str
    instance_id: str


class ReportTask(ExpectedRevision):
    delivery_id: str
    instance_id: str | None
    report_id: str
    outcome: str
    result: dict[str, Any] = Field(repr=False)


def identifier(value: str) -> UUID:
    try:
        result = UUID(value)
        if result.version != 4 or str(result) != value:
            raise ValueError()
        return result
    except (ValueError, AttributeError):
        raise TaskValidationError() from None


def scalar(value: object) -> object:
    return (
        value.isoformat()
        if isinstance(value, datetime)
        else str(value)
        if isinstance(value, UUID)
        else value
    )


def summary(value: TaskView) -> dict[str, object]:
    result = {
        key: scalar(item)
        for key, item in asdict(value.fact).items()
        if key not in {"delivery_epoch", "review_required"}
    }
    observed = value.observation()
    result.update(
        has_result=value.fact.report_id is not None,
        has_reconciliation=value.fact.status == "reconciled",
        deadline_at=scalar(observed.deadline_at),
        observation=observed.state,
        observation_reason=observed.reason,
        requires_manual_review=observed.requires_manual_review,
        checked_at=scalar(value.checked_at),
    )
    return result


def pull_summary(value: TaskPull) -> dict[str, object]:
    return {key: scalar(item) for key, item in asdict(value).items()}


async def service_actor(request: Request) -> tuple[TaskOperations, TaskActor]:
    service = getattr(request.app.state, "device_tasks", None)
    if service is None:
        raise TaskUnavailableError()
    service = cast(TaskOperations, service)
    actor = await service.actor(bearer(request))
    await service.run(service.tasks.preflight(actor))
    return service, actor


async def read_query(request: Request, allowed: set[str]) -> dict[str, str]:
    query = request.query_params
    if any(key not in allowed or len(query.getlist(key)) != 1 for key in query):
        raise TaskValidationError()
    async for chunk in request.stream():
        if chunk:
            raise TaskValidationError()
    return dict(query)


async def parsed(request: Request, model: type[EmptyBody]) -> Any:
    if request.query_params:
        raise TaskValidationError()
    json_source(request)
    return await body(request, model)


@router.post("/device-tasks")
async def create(request: Request) -> JSONResponse:
    service, actor = await service_actor(request)
    value = await parsed(request, CreateTask)
    result = await service.run(
        service.tasks.create(
            actor,
            identifier(value.task_id),
            identifier(value.device_id),
            value.task_type,
            value.task_version,
            value.timeout_seconds,
            value.input,
            request.state.request_id,
        )
    )
    return JSONResponse(dict(code=201, message="success", data=summary(result)), status_code=201)


@router.get("/device-tasks")
async def page(request: Request) -> JSONResponse:
    service, actor = await service_actor(request)
    query = await read_query(request, {"device_id", "page", "page_size", "status"})
    values = [query.get("page", "1"), query.get("page_size", "20")]
    if any(not value.isascii() or not value.isdigit() or len(value) > 9 for value in values):
        raise TaskValidationError()
    page, size = map(int, values)
    items, total = await service.run(
        service.tasks.page(
            actor,
            identifier(query["device_id"]) if "device_id" in query else None,
            page,
            size,
            query.get("status"),
        )
    )
    return success(
        dict(items=[summary(item) for item in items], total=total, page=page, page_size=size)
    )


@router.get("/device-tasks/{task_id}")
async def detail(task_id: str, request: Request) -> JSONResponse:
    service, actor = await service_actor(request)
    await read_query(request, set())
    return success(summary(await service.run(service.tasks.get(actor, identifier(task_id)))))


@router.get("/device-tasks/{task_id}/payload")
async def payload(task_id: str, request: Request) -> JSONResponse:
    service, actor = await service_actor(request)
    query = await read_query(request, {"kind"})
    if set(query) != {"kind"}:
        raise TaskValidationError()
    result = await service.run(
        service.tasks.payload(actor, identifier(task_id), query["kind"], request.state.request_id)
    )
    return success(dict(task_id=str(identifier(task_id)), kind=query["kind"], payload=result))


@router.post("/device-tasks/{task_id}/cancellations")
async def cancel(task_id: str, request: Request) -> JSONResponse:
    service, actor = await service_actor(request)
    value = await parsed(request, ExpectedRevision)
    result = await service.run(
        service.tasks.close(
            actor, identifier(task_id), value.expected_revision, request.state.request_id
        )
    )
    return success(summary(result))


@router.post("/device-tasks/{task_id}/reconciliations")
async def reconcile(task_id: str, request: Request) -> JSONResponse:
    service, actor = await service_actor(request)
    value = await parsed(request, ReconcileTask)
    result = await service.run(
        service.tasks.close(
            actor,
            identifier(task_id),
            value.expected_revision,
            request.state.request_id,
            resolution=value.resolution,
            stopped=value.execution_stopped,
            evidence=value.evidence,
        )
    )
    return success(summary(result))


@router.post("/device-task-pulls")
async def pull(request: Request) -> JSONResponse:
    service, actor = await service_actor(request)
    value = await parsed(request, PullTask)
    result, created = await service.run(
        service.tasks.pull(actor, identifier(value.pull_id), request.state.request_id)
    )
    status = 201 if created else 200
    return JSONResponse(
        dict(code=status, message="success", data=pull_summary(result)), status_code=status
    )


@router.get("/device-task-pulls/{pull_id}")
async def recover(pull_id: str, request: Request) -> JSONResponse:
    service, actor = await service_actor(request)
    await read_query(request, set())
    result, _ = await service.run(
        service.tasks.pull(actor, identifier(pull_id), request.state.request_id, read=True)
    )
    return success(pull_summary(result))


@router.post("/device-tasks/{task_id}/starts")
async def start(task_id: str, request: Request) -> JSONResponse:
    service, actor = await service_actor(request)
    value = await parsed(request, StartTask)
    result = await service.run(
        service.tasks.start(
            actor,
            identifier(task_id),
            identifier(value.delivery_id),
            identifier(value.instance_id),
            value.expected_revision,
            request.state.request_id,
        )
    )
    return success(summary(result))


@router.post("/device-tasks/{task_id}/reports")
async def report(task_id: str, request: Request) -> JSONResponse:
    service, actor = await service_actor(request)
    value = await parsed(request, ReportTask)
    result = await service.run(
        service.tasks.report(
            actor,
            identifier(task_id),
            identifier(value.delivery_id),
            identifier(value.instance_id) if value.instance_id is not None else None,
            identifier(value.report_id),
            value.outcome,
            value.expected_revision,
            value.result,
            request.state.request_id,
        )
    )
    return success(summary(result))
