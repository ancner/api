"""Allowlisted JSON log fields: never serialize arbitrary messages or exception values."""

import json
import logging
import os
from datetime import UTC, datetime

EVENTS = frozenset(
    {"application_started", "application_stopped", "request_completed", "request_failed"}
)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        event = getattr(record, "event", "diagnostic")
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "service": "api-platform",
            "event": event if event in EVENTS else "diagnostic",
            "environment": (
                os.environ.get("API_ENVIRONMENT")
                if os.environ.get("API_ENVIRONMENT") in {"development", "test", "production"}
                else "unspecified"
            ),
        }
        for key in ("status_code", "duration_ms"):
            value = getattr(record, key, None)
            if isinstance(value, (int, float)):
                payload[key] = value
        request_id = getattr(record, "request_id", "")
        if isinstance(request_id, str) and len(request_id) == 32:
            if all(char in "0123456789abcdef" for char in request_id):
                payload["request_id"] = request_id
        if record.exc_info and record.exc_info[0]:
            payload["exception_type"] = record.exc_info[0].__name__
        return json.dumps(payload, ensure_ascii=False)
