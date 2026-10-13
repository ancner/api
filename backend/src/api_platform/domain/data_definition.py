"""Explicit, bounded JSON policy persistence contract; no executable schema language."""

from typing import Literal, cast

from api_platform.domain.data_rules import (
    DataPolicy,
    DataValidationError,
    FieldRule,
    Json,
    JsonKind,
    ProjectionRule,
)

LiteralMode = Literal["fields", "content"]
LiteralScope = Literal["owner", "type"]


def _object(value: Json, allowed: set[str], required: set[str]) -> dict[str, Json]:
    if not isinstance(value, dict) or not set(value) <= allowed or not required <= set(value):
        raise DataValidationError()
    return value


def _string(value: Json) -> str:
    if not isinstance(value, str):
        raise DataValidationError()
    return value


def _strings(value: Json, limit: int) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > limit:
        raise DataValidationError()
    return tuple(_string(item) for item in value)


def _boolean(value: Json) -> bool:
    if not isinstance(value, bool):
        raise DataValidationError()
    return value


def _integer(value: Json) -> int:
    if type(value) is not int:
        raise DataValidationError()
    return value


def decode_definition(value: Json) -> DataPolicy:
    definition = _object(
        value,
        {"mode", "scope", "pointers", "fields", "projections", "canonical_version"},
        {"mode", "scope"},
    )
    raw_fields = definition.get("fields", [])
    raw_projections = definition.get("projections", [])
    if not isinstance(raw_fields, list) or len(raw_fields) > 32:
        raise DataValidationError()
    if not isinstance(raw_projections, list) or len(raw_projections) > 8:
        raise DataValidationError()
    fields: list[FieldRule] = []
    for value in raw_fields:
        rule = _object(
            value,
            {"pointer", "kinds", "required", "min_length", "max_length"},
            {"pointer", "kinds"},
        )
        fields.append(
            FieldRule(
                _string(rule["pointer"]),
                cast(tuple[JsonKind, ...], _strings(rule["kinds"], 6)),
                _boolean(rule.get("required", True)),
                _integer(rule.get("min_length", 0)),
                _integer(rule.get("max_length", 65536)),
            )
        )
    projections: list[ProjectionRule] = []
    for value in raw_projections:
        projection = _object(
            value, {"code", "pointer", "low_sensitivity"}, {"code", "pointer", "low_sensitivity"}
        )
        projections.append(
            ProjectionRule(
                _string(projection["code"]),
                _string(projection["pointer"]),
                _boolean(projection["low_sensitivity"]),
            )
        )
    mode = _string(definition["mode"])
    scope = _string(definition["scope"])
    version = _string(definition.get("canonical_version", "jcs-1"))
    if mode not in {"fields", "content"} or scope not in {"owner", "type"} or version != "jcs-1":
        raise DataValidationError()
    return DataPolicy(
        cast("LiteralMode", mode),
        cast("LiteralScope", scope),
        _strings(definition.get("pointers", []), 8),
        tuple(fields),
        tuple(projections),
    )


def encode_definition(policy: DataPolicy) -> dict[str, Json]:
    return {
        "mode": policy.mode,
        "scope": policy.scope,
        "canonical_version": policy.canonical_version,
        "pointers": list(policy.pointers),
        "fields": [
            {
                "pointer": field.pointer,
                "kinds": list(field.kinds),
                "required": field.required,
                "min_length": field.min_length,
                "max_length": field.max_length,
            }
            for field in policy.fields
        ],
        "projections": [
            {
                "code": projection.code,
                "pointer": projection.pointer,
                "low_sensitivity": projection.low_sensitivity,
            }
            for projection in policy.projections
        ],
    }
