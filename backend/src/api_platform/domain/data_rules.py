"""Bounded, framework-independent data policy rules (ADR-022)."""

import math
import re
from dataclasses import dataclass
from typing import Literal, Protocol, TypeAlias

Json: TypeAlias = "None | bool | int | float | str | list[Json] | dict[str, Json]"
JsonKind = Literal["null", "boolean", "number", "string", "array", "object"]


class DataValidationError(ValueError):
    def __init__(self) -> None:
        super().__init__("Invalid data or policy")


def validate_payload(payload: Json) -> None:
    if not isinstance(payload, dict):
        raise DataValidationError()
    pending: list[tuple[Json, int]] = [(payload, 1)]
    nodes = 0
    while pending:
        value, depth = pending.pop()
        nodes += 1
        if nodes > 10000 or depth > 20:
            raise DataValidationError()
        strings: list[str] = []
        if isinstance(value, dict):
            strings.extend(value.keys())
            pending.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, list):
            pending.extend((child, depth + 1) for child in value)
        elif isinstance(value, str):
            strings.append(value)
        elif isinstance(value, bool) or value is None:
            pass
        elif isinstance(value, (int, float)):
            if isinstance(value, int):
                invalid = abs(value) > (1 << 53) - 1
            else:
                invalid = not math.isfinite(value) or (
                    value.is_integer() and abs(value) > (1 << 53) - 1
                )
            if invalid:
                raise DataValidationError()
        else:
            raise DataValidationError()
        for text in strings:
            if not isinstance(text, str) or "\x00" in text:
                raise DataValidationError()
            try:
                text.encode("utf-8", errors="strict")
            except UnicodeError:
                raise DataValidationError() from None


class Canonicalizer(Protocol):
    def encode(self, value: Json) -> bytes: ...


@dataclass(frozen=True)
class TypeLifecycle:
    status: Literal["draft", "active", "paused"] = "draft"
    revision: int = 1

    def transition(
        self, target: Literal["draft", "active", "paused"], expected: int
    ) -> "TypeLifecycle":
        allowed = {"draft": {"active"}, "active": {"paused"}, "paused": {"active"}}
        if expected != self.revision or target not in allowed.get(self.status, set()):
            raise DataValidationError()
        return TypeLifecycle(target, self.revision + 1)

    def edit(self, expected: int) -> "TypeLifecycle":
        if self.status != "draft" or expected != self.revision:
            raise DataValidationError()
        return TypeLifecycle("draft", self.revision + 1)


def validate_type_labels(code: str, name: str) -> None:
    if not re.fullmatch(r"[a-z][a-z0-9_-]{2,63}", code) or not 1 <= len(name) <= 100:
        raise DataValidationError()
    try:
        name.encode("utf-8", errors="strict")
    except UnicodeError:
        raise DataValidationError() from None
    if "\x00" in name:
        raise DataValidationError()


def pointer_parts(pointer: str) -> tuple[str, ...]:
    if not pointer.startswith("/") or len(pointer) > 1024:
        raise DataValidationError()
    parts = pointer[1:].split("/")
    if len(parts) > 20:
        raise DataValidationError()
    for part in parts:
        if re.search(r"~(?![01])", part) or "\x00" in part:
            raise DataValidationError()
        try:
            part.encode("utf-8", errors="strict")
        except UnicodeError:
            raise DataValidationError() from None
    return tuple(part.replace("~1", "/").replace("~0", "~") for part in parts)


def lookup(payload: Json, pointer: str) -> tuple[bool, Json]:
    value = payload
    for part in pointer_parts(pointer):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", part):
            # Bound before int conversion; huge hostile indexes must remain ordinary misses.
            if len(part) > 5 or int(part) >= len(value):
                return False, None
            value = value[int(part)]
        else:
            return False, None
    return True, value


def kind(value: Json) -> JsonKind:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    return "object" if isinstance(value, dict) else "array"


@dataclass(frozen=True)
class FieldRule:
    pointer: str
    kinds: tuple[JsonKind, ...]
    required: bool = True
    min_length: int = 0
    max_length: int = 65536

    def __post_init__(self) -> None:
        pointer_parts(self.pointer)
        if (
            not self.kinds
            or len(set(self.kinds)) != len(self.kinds)
            or not set(self.kinds) <= {"null", "boolean", "number", "string", "array", "object"}
            or not 0 <= self.min_length <= self.max_length <= 65536
        ):
            raise DataValidationError()


@dataclass(frozen=True)
class ProjectionRule:
    code: str
    pointer: str
    low_sensitivity: bool

    def __post_init__(self) -> None:
        pointer_parts(self.pointer)
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", self.code) or not self.low_sensitivity:
            raise DataValidationError()


@dataclass(frozen=True)
class DataPolicy:
    mode: Literal["fields", "content"]
    scope: Literal["owner", "type"]
    pointers: tuple[str, ...] = ()
    fields: tuple[FieldRule, ...] = ()
    projections: tuple[ProjectionRule, ...] = ()
    canonical_version: Literal["jcs-1"] = "jcs-1"

    def __post_init__(self) -> None:
        if (
            self.mode not in {"fields", "content"}
            or self.scope not in {"owner", "type"}
            or self.canonical_version != "jcs-1"
            or len(self.fields) > 32
            or len(self.projections) > 8
            or len({item.pointer for item in self.fields}) != len(self.fields)
            or len({item.code for item in self.projections}) != len(self.projections)
        ):
            raise DataValidationError()
        if self.mode == "content" and self.pointers:
            raise DataValidationError()
        if self.mode == "fields" and (
            not 1 <= len(self.pointers) <= 8 or len(set(self.pointers)) != len(self.pointers)
        ):
            raise DataValidationError()
        for pointer in self.pointers:
            pointer_parts(pointer)

    def identity(self, payload: dict[str, Json]) -> Json:
        for rule in self.fields:
            present, value = lookup(payload, rule.pointer)
            if not present:
                if rule.required:
                    raise DataValidationError()
                continue
            if kind(value) not in rule.kinds:
                raise DataValidationError()
            if isinstance(value, str) and not rule.min_length <= len(value) <= rule.max_length:
                raise DataValidationError()
        if self.mode == "content":
            return payload
        selected: dict[str, Json] = {}
        for pointer in sorted(self.pointers):
            present, value = lookup(payload, pointer)
            if not present or value is None or isinstance(value, (dict, list)) or value == "":
                raise DataValidationError()
            selected[pointer] = value
        return selected

    def project(self, payload: dict[str, Json]) -> dict[str, Json]:
        result: dict[str, Json] = {}
        for rule in self.projections:
            present, value = lookup(payload, rule.pointer)
            if present:
                if isinstance(value, (list, dict)):
                    raise DataValidationError()
                result[rule.code] = value
        return result
