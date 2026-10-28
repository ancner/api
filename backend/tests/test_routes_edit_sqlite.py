"""Editable routes (ADR-047 R2): update, increment, upsert, exists, filters, delete and clear.

Run on the local SQLite stack like the sibling files; the optimistic lock itself is a plain
compare-and-swap UPDATE, so its PostgreSQL behaviour is covered by the same statement.
"""

import pytest
import sqlalchemy as sa
from test_routes_sqlite import make_calls, route_spec
from test_status_claims_sqlite import Env, env  # noqa: F401  (pytest fixture import)

from api_platform.application.data_records import DataConflict
from api_platform.application.data_routes import RouteService
from api_platform.application.data_types import DataTypeService
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import IdentityForbidden, IdentityNotFound
from api_platform.domain.data_definition import decode_definition
from api_platform.domain.data_routes import PRESETS
from api_platform.domain.data_rules import DataValidationError
from api_platform.infrastructure.data_routes import route_work
from api_platform.infrastructure.data_types import SqlDataTypeWork

TABLE_DEFINITION = {
    "mode": "fields",
    "scope": "type",
    "pointers": ["/key"],
    "fields": [
        {"pointer": "/key", "kinds": ["string"], "required": True, "max_length": 64},
        {"pointer": "/count", "kinds": ["number"], "required": False},
        {"pointer": "/note", "kinds": ["string"], "required": False, "max_length": 100},
    ],
    "projections": [
        {"code": "key", "pointer": "/key", "low_sensitivity": True},
        {"code": "count", "pointer": "/count", "low_sensitivity": True},
    ],
    "canonical_version": "jcs-1",
}
MEMBER_SCOPES = {"data.submit", "data.read", "data.payload.read"}


async def table_env(env: Env):  # noqa: F811
    """An editable route with a model that dedups on `key`."""
    routes = RouteService(lambda: route_work(env.sessions))
    types = DataTypeService(lambda: SqlDataTypeWork(env.sessions), "d1")
    spec = route_spec(
        "tables",
        name="数据表",
        preset="table",
        editable=True,
        methods=(*PRESETS["table"].methods, "clear"),  # clear is never bound by default
    )
    route = await routes.create(env.admin, spec, "r")
    created = await types.create(
        env.admin, "settings_tbl", "Settings", decode_definition(TABLE_DEFINITION), "r", 1, "tables"
    )
    await types.status(env.admin, created.id, 1, "active", "r")
    return make_calls(env), routes, route


def caller(calls, actor):
    async def call(method, body, who=actor):
        return await calls.call(who, "tables", method, {"model": "settings_tbl", **body}, "ip", "r")

    return call


async def test_update_increment_upsert_exists_and_field_filters(env: Env) -> None:  # noqa: F811
    calls, _routes, _route = await table_env(env)
    worker = await env.user_actor(MEMBER_SCOPES)
    other = await env.user_actor(MEMBER_SCOPES)
    call = caller(calls, worker)

    made = await call("create", {"data": {"key": "a", "count": 1, "note": "n"}})
    assert made.body["id"] == 1
    first = (await call("get", {"id": 1})).body["data"]
    assert (first["version"], first["count"], first["note"]) == (1, 1, "n")

    # update merges fields, bumps the version, re-encrypts and refreshes the list columns
    changed = await call("update", {"id": 1, "data": {"count": 5, "note": None}})
    assert changed.body == {"code": 200, "message": "success", "id": 1, "version": 2}
    row = (await call("get", {"id": 1})).body["data"]
    assert (row["count"], row["version"], "note" in row) == (5, 2, False)
    assert row["updated_at"] >= row["created_at"]
    listed = (await call("list", {})).body["data"]["items"][0]
    assert listed["count"] == 5 and listed["version"] == 2

    # optimistic lock: a stale version is refused instead of overwriting
    with pytest.raises(DataConflict) as stale:
        await call("update", {"id": 1, "data": {"count": 9}, "version": 1})
    assert stale.value.code == "DATA_VERSION_CONFLICT"
    assert (await call("update", {"id": 1, "data": {"count": 9}, "version": 2})).body[
        "version"
    ] == 3

    # changing the identifying field into another record's value is a duplicate, and harmless
    await call("create", {"data": {"key": "b", "count": 0}})
    with pytest.raises(DataConflict) as clash:
        await call("update", {"id": 2, "data": {"key": "a"}})
    assert clash.value.code == "DATA_DUPLICATE"
    assert (await call("get", {"id": 2})).body["data"]["key"] == "b"

    # members only change their own records; bad input is refused
    with pytest.raises(IdentityNotFound):
        await call("update", {"id": 1, "data": {"count": 1}}, other)
    with pytest.raises(DataValidationError):
        await call("update", {"id": 1, "data": {"count": "not a number"}})
    with pytest.raises(IdentityNotFound):
        await call("update", {"id": 99, "data": {"count": 1}})

    # increment is a read-modify-write on a number field
    bumped = await call("increment", {"id": 1, "field": "count", "by": 2.5})
    assert (bumped.body["value"], bumped.body["version"]) == (11.5, 4)
    for bad in (
        {"field": "key", "by": 1},
        {"field": "nothing", "by": 1},
        {"field": "count", "by": True},
    ):
        with pytest.raises(DataValidationError):
            await call("increment", {"id": 1, **bad})

    # upsert finds the record by its identifying fields
    again = await call("upsert", {"data": {"key": "a", "count": 100}})
    assert again.status == 200 and again.body["id"] == 1 and again.body["created"] is False
    fresh = await call("upsert", {"data": {"key": "c", "count": 7}})
    assert fresh.status == 201 and fresh.body["id"] == 3 and fresh.body["created"] is True
    assert (await call("get", {"id": 1})).body["data"]["count"] == 100

    # exists and field filters (list-display fields only)
    assert (await call("exists", {"data": {"key": "b"}})).body["data"] == {"exists": True, "id": 2}
    assert (await call("exists", {"data": {"key": "zzz"}})).body["data"]["exists"] is False
    hits = (await call("list", {"where": {"key": "c"}})).body["data"]
    assert [r["id"] for r in hits["items"]] == [3] and hits["total"] == 1
    assert (await call("count", {"where": {"count": 100}})).body["data"] == {"total": 1}
    with pytest.raises(DataValidationError):
        await call("list", {"where": {"note": "x"}})  # not a list-display field


async def test_deleting_and_clearing_is_for_managers_and_confirmed(env: Env) -> None:  # noqa: F811
    calls, _routes, _route = await table_env(env)
    worker = await env.user_actor(MEMBER_SCOPES)
    call = caller(calls, worker)

    for key in ("a", "b", "c", "d"):
        await call("create", {"data": {"key": key, "count": 1}})
    with pytest.raises(IdentityForbidden):  # members cannot delete
        await call("delete", {"id": 1})
    with pytest.raises(AuthenticationFailed):
        await call("delete", {"id": 1}, None)
    assert (await call("delete", {"id": 1}, env.admin)).body["id"] == 1
    with pytest.raises(IdentityNotFound):
        await call("get", {"id": 1}, env.admin)
    with pytest.raises(IdentityNotFound):
        await call("delete", {"id": 1}, env.admin)
    batch = await call("batchDelete", {"ids": [2, 3, 77]}, env.admin)
    assert batch.body["deleted"] == 2
    assert batch.body["errors"] == [{"id": 77, "error": "NOT_FOUND"}]
    with pytest.raises(DataValidationError):  # the model code must be repeated
        await call("clear", {"confirm": "yes"}, env.admin)
    cleared = await call("clear", {"confirm": "settings_tbl"}, env.admin)
    assert cleared.body["deleted"] == 1  # only "d" was left
    # numbering keeps counting; numbers are never reused
    assert (await call("create", {"data": {"key": "f", "count": 1}})).body["id"] == 5
    async with env.sessions() as session:
        other_models = await session.scalar(
            sa.text("select count(*) from data_records where type_id = :t"),
            {"t": env.type_id.hex},
        )
    assert other_models == 0  # clearing one model never touches another


async def test_edit_access_follows_the_route_and_guests_edit_any_record(env: Env) -> None:  # noqa: F811
    calls, routes, route = await table_env(env)
    worker = await env.user_actor(MEMBER_SCOPES)
    call = caller(calls, worker)
    await call("create", {"data": {"key": "a", "count": 1}})
    with pytest.raises(IdentityNotFound):  # anonymous editing is closed by default
        await call("update", {"id": 1, "data": {"count": 2}}, None)
    spec = route.spec
    open_route = route_spec(
        "tables",
        name=spec.name,
        preset="table",
        editable=True,
        methods=spec.methods,
        access={"submit": "members", "claim": "members", "read": "public", "edit": "public"},
    )
    await routes.update(env.admin, route.id, route.revision, open_route, "r")
    edited = await call("update", {"id": 1, "data": {"count": 2}}, None)
    assert edited.body["version"] == 2  # the route admits guests, so ownership does not apply
    assert (await call("get", {"id": 1}, None)).body["data"]["count"] == 2
    with pytest.raises(AuthenticationFailed):  # deleting stays managers-only, even when public
        await call("delete", {"id": 1}, None)
