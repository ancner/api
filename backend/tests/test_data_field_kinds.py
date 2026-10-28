"""JSON (object|array) and long-string fields are expressible with the existing contract."""

import pytest

from api_platform.domain.data_definition import decode_definition
from api_platform.domain.data_rules import DataValidationError

DEFINITION = {
    "mode": "content",
    "scope": "type",
    "canonical_version": "jcs-1",
    "pointers": [],
    "fields": [
        {"pointer": "/title", "kinds": ["string"], "required": True, "max_length": 100},
        {"pointer": "/meta", "kinds": ["object", "array"], "required": True},
        {"pointer": "/notes", "kinds": ["string"], "required": False, "max_length": 10000},
    ],
    "projections": [{"code": "title", "pointer": "/title", "low_sensitivity": True}],
}


def test_json_and_long_text_fields_validate_values() -> None:
    policy = decode_definition(DEFINITION)  # type: ignore[arg-type]
    good = {"title": "t", "meta": {"a": [1, {"b": None}]}, "notes": "x" * 9000}
    assert policy.identity(good) == good
    assert policy.identity({"title": "t", "meta": [1, 2]}) is not None
    assert policy.project(good) == {"title": "t"}
    for bad in (
        {"title": "t", "meta": "string"},
        {"title": "t", "meta": 5},
        {"title": "t"},
        {"title": "t", "meta": {}, "notes": "x" * 10001},
    ):
        with pytest.raises(DataValidationError):
            policy.identity(bad)  # type: ignore[arg-type]


def test_json_fields_cannot_be_projected_or_used_for_field_dedup() -> None:
    policy = decode_definition(
        {**DEFINITION, "projections": [{"code": "m", "pointer": "/meta", "low_sensitivity": True}]}  # type: ignore[arg-type]
    )
    with pytest.raises(DataValidationError):
        policy.project({"title": "t", "meta": {"a": 1}})
    by_field = decode_definition({**DEFINITION, "mode": "fields", "pointers": ["/meta"]})  # type: ignore[arg-type]
    with pytest.raises(DataValidationError):
        by_field.identity({"title": "t", "meta": {"a": 1}})
