"""Make the PostgreSQL-first Core schema usable on SQLite for local development.

Only affects the SQLite dialect; PostgreSQL behaviour is untouched. SQLite lacks real
row locking and many PG functions, so this is *not* a substitute for the PostgreSQL
integration suite -- it exists so the product can be run and iterated on locally.
"""

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.dialects import sqlite
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.ext.compiler import compiles

_NAIVE_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


@compiles(JSONB, "sqlite")
def _jsonb_as_json(type_: object, compiler: object, **kw: object) -> str:
    return "JSON"


class _UtcDateTime(sqlite.DATETIME):
    """SQLite has no time zones: store UTC, always return aware UTC values."""

    def bind_processor(self, dialect):  # type: ignore[no-untyped-def]
        inner = super().bind_processor(dialect)

        def process(value: datetime | None):  # type: ignore[no-untyped-def]
            if value is not None and value.tzinfo is not None:
                value = value.astimezone(UTC).replace(tzinfo=None)
            return inner(value) if inner else value

        return process

    def result_processor(self, dialect, coltype):  # type: ignore[no-untyped-def]
        inner = super().result_processor(dialect, coltype)

        def process(value):  # type: ignore[no-untyped-def]
            result = inner(value) if inner else value
            return result.replace(tzinfo=UTC) if isinstance(result, datetime) else result

        return process


sqlite.dialect.colspecs[sa.DateTime] = _UtcDateTime


def _now() -> str:
    return datetime.now(UTC).strftime(_NAIVE_FORMAT)


def install_connection_hooks(engine: Engine) -> None:
    """Pragmas and the handful of PostgreSQL functions the queries call."""

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _record):  # type: ignore[no-untyped-def]
        dbapi_connection.create_function("clock_timestamp", 0, _now)
        dbapi_connection.create_function("statement_timestamp", 0, _now)
        dbapi_connection.create_function("octet_length", 1, lambda v: len(v) if v else 0)
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()
