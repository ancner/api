"""Aggregate mapping for migration comparisons, with explicit import registration."""

from api_platform.infrastructure.claim_schema import data_claim_requests, data_publications
from api_platform.infrastructure.data_schema import data_key_bindings, data_records, data_types
from api_platform.infrastructure.identity_schema import metadata
from api_platform.infrastructure.status_schema import (
    data_access_keys,
    data_record_states,
    data_type_settings,
)
from api_platform.infrastructure.task_schema import (
    device_task_payloads,
    device_task_pull_requests,
    device_tasks,
)

__all__ = [
    "metadata",
    "device_tasks",
    "device_task_payloads",
    "device_task_pull_requests",
    "data_key_bindings",
    "data_types",
    "data_records",
    "data_publications",
    "data_claim_requests",
    "data_record_states",
    "data_type_settings",
    "data_access_keys",
]
