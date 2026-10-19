"""ADR-027 control invariants; no execution, lease recovery or business side effects."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from api_platform.domain.data_rules import (
    Canonicalizer,
    DataValidationError,
    Json,
    validate_payload,
)

TASK_MACHINE_ACTIONS = frozenset({"task.read", "task.payload.read", "task.pull", "task.execute"})
TASK_ACTIONS = TASK_MACHINE_ACTIONS | {"task.manage", "task.reconcile"}
TASK_TERMINAL = frozenset({"succeeded", "failed", "cancelled", "reconciled"})
TASK_STATES = TASK_TERMINAL | {"queued", "delivered", "running"}
TASK_KINDS = frozenset({"input", "result", "reconciliation"})
MAX_TASK_REVISION = 2147483647


class TaskValidationError(ValueError):
    def __init__(self) -> None:
        super().__init__("Invalid task request or facts")


class TaskUnavailableError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Task protection unavailable")


def validate_task_labels(task_type: str, version: int, timeout: int) -> None:
    if (
        not isinstance(task_type, str)
        or re.fullmatch(r"[a-z][a-z0-9_-]{2,63}", task_type) is None
        or type(version) is not int
        or not 1 <= version <= MAX_TASK_REVISION
        or type(timeout) is not int
        or not 30 <= timeout <= 86400
    ):
        raise TaskValidationError()


def encode_task_payload(canonicalizer: Canonicalizer, payload: dict[str, Json], kind: str) -> bytes:
    if kind not in TASK_KINDS or (kind == "reconciliation" and not payload):
        raise TaskValidationError()
    try:
        validate_payload(payload)
        encoded = canonicalizer.encode(payload)
    except (DataValidationError, ValueError, TypeError, OverflowError):
        raise TaskValidationError() from None
    if len(encoded) > 8192:
        raise TaskValidationError()
    return encoded


@dataclass(frozen=True)
class TaskObservation:
    state: Literal["queued", "in_progress", "result_unknown", "terminal"]
    reason: str | None
    deadline_at: datetime | None
    requires_manual_review: bool


def observe_task(
    *,
    status: str,
    timeout_seconds: int,
    updated_at: datetime,
    delivered_at: datetime | None,
    delivery_epoch: int | None,
    current_epoch: int,
    device_status: str,
    review_required: bool,
    checked_at: datetime,
) -> TaskObservation:
    if (
        status not in TASK_STATES
        or type(timeout_seconds) is not int
        or not 30 <= timeout_seconds <= 86400
        or type(current_epoch) is not int
        or not 1 <= current_epoch <= 9223372036854775807
        or type(review_required) is not bool
        or device_status not in {"active", "disabled"}
        or updated_at.utcoffset() is None
        or checked_at.utcoffset() is None
        or (delivered_at is None) != (delivery_epoch is None)
        or (delivered_at is not None and delivered_at.utcoffset() is None)
        or (
            delivery_epoch is not None
            and (type(delivery_epoch) is not int or not 1 <= delivery_epoch <= 9223372036854775807)
        )
        or (
            status in {"delivered", "running", "succeeded", "failed", "reconciled"}
            and delivered_at is None
        )
        or (status in {"queued", "cancelled"} and delivered_at is not None)
        or (delivered_at is not None and delivered_at > updated_at)
        or (status in {"queued", "cancelled", "succeeded", "failed"} and review_required)
    ):
        raise TaskValidationError()
    try:
        deadline = (
            delivered_at.astimezone(UTC) + timedelta(seconds=timeout_seconds)
            if delivered_at
            else None
        )
    except OverflowError:
        raise TaskValidationError() from None
    if status in TASK_TERMINAL:
        return TaskObservation("terminal", None, deadline, False)
    if status == "queued":
        return TaskObservation("queued", None, None, False)
    reason = None
    if checked_at < updated_at:
        reason = "clock_anomaly"
    elif device_status == "disabled":
        reason = "device_disabled"
    elif current_epoch != delivery_epoch:
        reason = "identity_changed"
    elif deadline is not None and checked_at >= deadline:
        reason = "deadline_exceeded"
    elif review_required:
        reason = "review_required"
    return TaskObservation(
        "result_unknown" if reason else "in_progress", reason, deadline, bool(reason)
    )
