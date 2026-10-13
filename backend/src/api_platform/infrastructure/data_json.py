"""Strict input decoding and RFC 8785 normalization; never echo input errors."""

import json
import math
from decimal import Decimal, DecimalException

import rfc8785

from api_platform.domain.data_rules import DataValidationError, Json

MAX_BODY_BYTES = 65536
MAX_INTEGER = (1 << 53) - 1


def _number(text: str) -> int | float:
    exact = Decimal(text)
    if not exact.is_finite() or (
        exact == exact.to_integral_value() and exact.copy_abs() > MAX_INTEGER
    ):
        raise DataValidationError()
    value = float(exact)
    if not math.isfinite(value) or (exact != 0 and value == 0):
        raise DataValidationError()
    return int(exact) if exact == exact.to_integral_value() else value


def _pairs(pairs: list[tuple[str, Json]]) -> dict[str, Json]:
    result: dict[str, Json] = {}
    for key, value in pairs:
        if key in result:
            raise DataValidationError()
        result[key] = value
    return result


def _constant(_: str) -> None:
    raise DataValidationError()


def _string(value: str) -> None:
    if "\x00" in value:
        raise DataValidationError()
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError:
        raise DataValidationError() from None


def decode_payload(body: bytes) -> dict[str, Json]:
    if len(body) > MAX_BODY_BYTES:
        raise DataValidationError()
    try:
        parsed: Json = json.loads(
            body.decode("utf-8", errors="strict"),
            object_pairs_hook=_pairs,
            parse_int=_number,
            parse_float=_number,
            parse_constant=_constant,
        )
    except (ValueError, UnicodeError, RecursionError, OverflowError, DecimalException):
        raise DataValidationError() from None
    if not isinstance(parsed, dict):
        raise DataValidationError()
    pending: list[tuple[Json, int]] = [(parsed, 1)]
    nodes = 0
    while pending:
        value, depth = pending.pop()
        nodes += 1
        if nodes > 10000 or depth > 20:
            raise DataValidationError()
        if isinstance(value, str):
            _string(value)
        elif isinstance(value, dict):
            for key, child in value.items():
                _string(key)
                pending.append((child, depth + 1))
        elif isinstance(value, list):
            pending.extend((child, depth + 1) for child in value)
    return parsed


class JcsCanonicalizer:
    def encode(self, value: Json) -> bytes:
        try:
            return rfc8785.dumps(value)
        except (ValueError, UnicodeError, RecursionError, OverflowError):
            raise DataValidationError() from None
