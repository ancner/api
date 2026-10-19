"""Task-only authenticated payload context; source-data context is deliberately unchanged."""

import re
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from api_platform.domain.data_rules import Json
from api_platform.domain.task_rules import TASK_KINDS, TaskValidationError, validate_task_labels


@dataclass(frozen=True, repr=False)
class TaskPayloadContext:
    task_id: UUID
    device_id: UUID
    task_type: str
    task_version: int
    kind: str
    instance_id: UUID | None
    report_id: UUID | None
    key_id: str
    format: str = "aes256gcm-1"

    def __post_init__(self) -> None:
        validate_task_labels(self.task_type, self.task_version, 30)
        if (
            any(
                not isinstance(value, UUID) or value.version != 4
                for value in (self.task_id, self.device_id)
            )
            or any(
                value is not None and (not isinstance(value, UUID) or value.version != 4)
                for value in (self.instance_id, self.report_id)
            )
            or not isinstance(self.key_id, str)
            or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.key_id) is None
            or self.kind not in TASK_KINDS
            or self.format != "aes256gcm-1"
            or (
                self.kind == "input"
                and (self.instance_id is not None or self.report_id is not None)
            )
            or (self.kind == "result" and self.report_id is None)
            or (self.kind == "reconciliation" and self.report_id is not None)
        ):
            raise TaskValidationError()


@dataclass(frozen=True, repr=False)
class TaskCiphertext:
    nonce: bytes
    ciphertext: bytes


class TaskProtector(Protocol):
    @property
    def active_key_id(self) -> str: ...
    def encrypt(self, payload: dict[str, Json], context: TaskPayloadContext) -> TaskCiphertext: ...
    def decrypt(self, value: TaskCiphertext, context: TaskPayloadContext) -> dict[str, Json]: ...
