"""Stored definitions must retain policy identity and cannot smuggle executable rules."""

import pytest

from api_platform.domain.data_definition import decode_definition, encode_definition
from api_platform.domain.data_rules import (
    DataPolicy,
    DataValidationError,
    FieldRule,
    ProjectionRule,
)


def test_policy_definition_roundtrip_preserves_optional_field_and_scope() -> None:
    policy = DataPolicy(
        "fields",
        "type",
        ("/account",),
        (FieldRule("/account", ("string",)), FieldRule("/region", ("string",), required=False)),
        (ProjectionRule("region", "/region", True),),
    )
    assert decode_definition(encode_definition(policy)) == policy
    serialized = encode_definition(policy)
    serialized["pointers"] = []
    assert policy.pointers == ("/account",)
    assert decode_definition({"mode": "content", "scope": "owner"}) == DataPolicy(
        "content", "owner"
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"scope": None},
        {"mode": "script"},
        {"canonical_version": "other"},
        {"pointers": "$.account"},
        {"pointers": ["/account", 1]},
        {"fields": [{"pointer": "/a", "kinds": ["string"], "required": "false"}]},
        {"fields": [{"pointer": "/a", "kinds": ["string"], "min_length": True}]},
        {"fields": [{"pointer": "/a", "kinds": ["string"], "max_length": 20.5}]},
        {"fields": [{"pointer": "/a", "kinds": ["unknown"]}]},
        {"fields": [{"pointer": "/a", "kinds": ["string"], "$ref": "forbidden"}]},
        {"fields": [None]},
        {"fields": [{"pointer": "/a", "kinds": ["string"]}] * 33},
        {"projections": [{"code": "region", "pointer": "/a"}]},
        {"projections": [{"code": "region", "pointer": "/a", "low_sensitivity": "true"}]},
        {"$ref": "forbidden"},
        {"script": "forbidden"},
    ],
)
def test_invalid_definition_refused_without_echo(changes: dict) -> None:
    with pytest.raises(DataValidationError, match="^Invalid data or policy$"):
        decode_definition({"mode": "content", "scope": "owner", **changes})
