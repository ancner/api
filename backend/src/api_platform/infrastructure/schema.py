"""Aggregate mapping for migration comparisons, with explicit import registration."""

from api_platform.infrastructure.claim_schema import data_claim_requests, data_publications
from api_platform.infrastructure.data_schema import data_key_bindings, data_records, data_types
from api_platform.infrastructure.identity_schema import metadata

__all__ = [
    "metadata",
    "data_key_bindings",
    "data_types",
    "data_records",
    "data_publications",
    "data_claim_requests",
]
