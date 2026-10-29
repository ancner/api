"""Request limits keyed by IP and by open request fields (ADR-048); pure rules, no storage.

A model declares *open fields*: top-level strings of a route call (next to ``model``) that are
used only to bucket requests, never stored. Rules combine the client address and/or those
fields. A field value is chosen by the client, so it can be forged: a field-only rule limits
well-behaved callers, an address rule is what holds against abuse.
"""

import hashlib
import re
from dataclasses import dataclass
from typing import Literal

from api_platform.domain.data_routes import closable_methods

MAX_OPEN_FIELDS = 4
MAX_RULES = 8
MAX_BY = 3
MAX_VALUE_LENGTH = 128
MAX_WINDOW_SECONDS = 86400
MAX_LIMIT = 100000
FIELD_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,31}$")
# Top-level request keys the methods themselves read, so a field may not take these names.
RESERVED_FIELDS = frozenset(
    {
        "model",
        "data",
        "id",
        "ids",
        "items",
        "order",
        "state",
        "status",
        "result",
        "version",
        "where",
        "field",
        "q",
        "after",
        "confirm",
        "created_from",
        "created_to",
        "page",
        "page_size",
        "limit",
        "offset",
        "created_at",
        "updated_at",
        "claim_count",
    }
)
Scope = Literal["guests", "all"]


@dataclass(frozen=True)
class Rule:
    by: tuple[str, ...]
    window: int
    limit: int
    methods: tuple[str, ...]
    scope: Scope


def valid_open_fields(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= MAX_OPEN_FIELDS
        and len(set(value)) == len(value)
        and all(
            isinstance(name, str) and FIELD_PATTERN.fullmatch(name) and name not in RESERVED_FIELDS
            for name in value
        )
    )


def parse_rules(value: object, fields: list[str]) -> list[Rule] | None:
    """The rules in storage form, or None when any of them is malformed."""
    if not isinstance(value, list) or len(value) > MAX_RULES:
        return None
    rules: list[Rule] = []
    for item in value:
        if not isinstance(item, dict) or set(item) - {"by", "window", "limit", "methods", "scope"}:
            return None
        by, window, limit = item.get("by"), item.get("window"), item.get("limit")
        methods, scope = item.get("methods", []), item.get("scope", "guests")
        if (
            not isinstance(by, list)
            or not 1 <= len(by) <= MAX_BY
            or len(set(by)) != len(by)
            or any(
                not isinstance(name, str) or (name != "ip" and name not in fields) for name in by
            )
            or type(window) is not int
            or not 1 <= window <= MAX_WINDOW_SECONDS
            or type(limit) is not int
            or not 1 <= limit <= MAX_LIMIT
            or not isinstance(methods, list)
            or len(set(methods)) != len(methods)
            or any(not isinstance(name, str) or name not in closable_methods() for name in methods)
            or scope not in ("guests", "all")
        ):
            return None
        rules.append(Rule(tuple(by), window, limit, tuple(methods), scope))
    return rules


def applicable(rules: list[Rule], method: str, guest: bool) -> list[tuple[int, Rule]]:
    """The rules that count this call, with their position (it is part of the counter key)."""
    return [
        (index, rule)
        for index, rule in enumerate(rules)
        if (not rule.methods or method in rule.methods) and (guest or rule.scope == "all")
    ]


def counter_key(
    type_id: object, index: int, rule: Rule, address: str, values: dict[str, str]
) -> str:
    """Redis key for one rule and one combination of address/field values; raw values are hashed."""
    parts = [address if name == "ip" else f"{name}={values[name]}" for name in rule.by]
    digest = hashlib.sha256("\x1f".join([str(type_id), str(index), *parts]).encode()).hexdigest()
    return f"api:limit:{digest}"
