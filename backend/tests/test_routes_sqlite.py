"""Routes, bound methods and the `model` parameter, run end-to-end on the local SQLite stack.

Same caveat as the sibling file: SQLite has no row locks, so concurrency (numbering, SKIP
LOCKED claims) is verified by the PostgreSQL integration suite; routing, binding, access and
the method behaviour here are the same code that runs in production.
"""

from uuid import UUID

import pytest
import sqlalchemy as sa
from test_status_claims_sqlite import RING, Env, env  # noqa: F401  (pytest fixture import)

from api_platform.application.data_queries import RecordQueryService
from api_platform.application.data_record_edits import RecordEditService
from api_platform.application.data_route_calls import RouteCallService
from api_platform.application.data_routes import RouteConflict, RouteService
from api_platform.application.data_types import DataTypeService
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import IdentityForbidden, IdentityNotFound
from api_platform.domain.data_definition import decode_definition
from api_platform.domain.data_routes import (
    PRESETS,
    RouteSpec,
    available_methods,
    default_access,
    validate_route,
)
from api_platform.domain.data_rules import DataValidationError
from api_platform.infrastructure.data_access import public_work
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer, decode_payload
from api_platform.infrastructure.data_queries import SqlQueryWork
from api_platform.infrastructure.data_record_edits import SqlEditWork
from api_platform.infrastructure.data_routes import route_work
from api_platform.infrastructure.data_types import SqlDataTypeWork


def route_spec(code: str = "inbox", **changes: object) -> RouteSpec:
    fields: dict[str, object] = {
        "code": code,
        "name": "收集箱",
        "preset": "inbox",
        "status": False,
        "claimable": False,
        "editable": False,
        "methods": PRESETS["inbox"].methods,
        "access": default_access(),
        "public_rate_limit": None,
    }
    fields.update(changes)
    return RouteSpec(**fields)  # type: ignore[arg-type]


def make_calls(env: Env) -> RouteCallService:  # noqa: F811
    protector = AeadDataProtector(RING, JcsCanonicalizer())
    return RouteCallService(
        lambda: public_work(env.sessions),
        env.public,
        env.records,
        env.claims,
        RecordQueryService(lambda: SqlQueryWork(env.sessions), protector, decode_payload),
        env.states,
        RecordEditService(
            lambda: SqlEditWork(env.sessions), protector, JcsCanonicalizer(), decode_payload
        ),
    )


def test_route_rules_tie_methods_to_capabilities() -> None:
    validate_route(route_spec())
    for bad in (
        {"code": "auth"},  # shadows a fixed address
        {"code": "Ab"},
        {"code": "ok_route", "methods": ("create", "updateState")},  # needs a status
        {"methods": ("create", "claim")},  # needs status + claimable
        {"status": False, "claimable": True},
        {"editable": False, "methods": ("create", "update")},  # needs an editable route
        {"methods": ("create", "create")},
        {"methods": ("create", "nonsense")},
        {"access": {"submit": "public"}},
        {"public_rate_limit": 0},
    ):
        with pytest.raises(DataValidationError):
            validate_route(route_spec(**bad))
    plain = available_methods(frozenset())
    assert plain["create"] is None
    assert plain["updateState"] is not None and "状态" in plain["updateState"]
    assert available_methods(frozenset({"status", "claimable"}))["claim"] is None


async def test_routes_are_managed_by_managers_and_protected_when_in_use(env: Env) -> None:  # noqa: F811
    routes = RouteService(lambda: route_work(env.sessions))
    worker = await env.user_actor()
    built_in = [r for r in await routes.list(env.admin) if r.spec.code == "open"]
    assert built_in and built_in[0].models == 1  # the fixture model lives there
    made = await routes.create(env.admin, route_spec(), "r")
    with pytest.raises(RouteConflict):
        await routes.create(env.admin, route_spec(), "r")  # the code is the public address
    with pytest.raises(IdentityForbidden):
        await routes.create(worker, route_spec("other_box"), "r")
    changed = await routes.update(
        env.admin, made.id, 1, route_spec(name="改名", public_rate_limit=30), "r"
    )
    assert (changed.revision, changed.spec.name) == (2, "改名")
    with pytest.raises(RouteConflict):
        await routes.update(env.admin, made.id, 1, route_spec(), "r")  # stale revision
    with pytest.raises(RouteConflict):
        await routes.update(env.admin, made.id, 2, route_spec("renamed"), "r")
    with pytest.raises(IdentityForbidden):
        await routes.delete(env.admin, built_in[0].id, "r")  # the built-in route stays
    await routes.delete(env.admin, made.id, "r")
    with pytest.raises(IdentityNotFound):
        await routes.get(env.admin, made.id)


async def record_id(env: Env, seq: int) -> UUID:  # noqa: F811
    async with env.sessions() as session:
        value = await session.scalar(
            sa.text("select id from data_records where type_id = :t and seq = :s"),
            {"t": env.type_id.hex, "s": seq},
        )
    return UUID(str(value))


async def test_pool_route_methods(env: Env) -> None:  # noqa: F811
    calls = make_calls(env)
    worker = await env.user_actor({"data.submit", "data.read", "data.payload.read", "data.claim"})

    async def call(actor, route, method, body):
        return await calls.call(actor, route, method, body, "1.2.3.4", "r")

    made = await call(worker, "open", "create", {"model": "pool", "data": {"label": "a"}})
    assert (made.status, made.body) == (201, {"code": 201, "message": "success", "id": 1})
    legacy = await call(worker, "open", "submit", {"model": "pool", "data": {"label": "b"}})
    assert legacy.body["id"] == 2  # old names stay valid on the built-in route
    batch = await call(
        worker, "open", "batchCreate", {"model": "pool", "data": [{"label": "c"}, {"label": "a"}]}
    )
    assert batch.body["ids"] == [3]
    assert batch.body["errors"] == [{"index": 1, "error": "DATA_DUPLICATE"}]
    got = await call(worker, "open", "claim", {"model": "pool"})
    assert got.body["data"] == {"id": 1, "label": "a"}
    stats = await call(env.admin, "open", "stateStats", {"model": "pool"})
    assert stats.body["data"] == {"unused": 2, "used": 1, "disabled": 0, "succeeded": 0}
    done = await call(
        worker, "open", "updateState", {"model": "pool", "id": 1, "state": "succeeded"}
    )
    assert done.status == 200 and await env.status_of(await record_id(env, 1)) == "succeeded"
    again = await call(worker, "open", "claim", {"model": "pool", "order": "lifo"})
    assert again.body["data"]["id"] == 3
    await call(worker, "open", "release", {"model": "pool", "id": 3})
    assert await env.status_of(await record_id(env, 3)) == "unused"
    with pytest.raises(IdentityForbidden):  # a claimer cannot disable records
        await call(worker, "open", "updateState", {"model": "pool", "id": 3, "state": "disabled"})
    disabled = await call(
        env.admin,
        "open",
        "batchUpdateState",
        {"model": "pool", "ids": [2, 3, 99], "state": "disabled"},
    )
    assert disabled.body["updated"] == 2
    assert disabled.body["errors"] == [{"id": 99, "error": "NOT_FOUND"}]
    with pytest.raises(AuthenticationFailed):
        await call(
            None, "open", "batchUpdateState", {"model": "pool", "ids": [1], "state": "unused"}
        )

    row = (await call(worker, "open", "get", {"model": "pool", "id": 1})).body["data"]
    assert (row["id"], row["status"], row["label"]) == (1, "succeeded", "a")
    listed = (await call(worker, "open", "list", {"model": "pool", "page_size": 2})).body["data"]
    assert listed["total"] == 3 and [r["id"] for r in listed["items"]] == [1, 2]
    counted = await call(worker, "open", "count", {"model": "pool", "status": "disabled"})
    assert counted.body["data"] == {"total": 2}
    schema = (await call(worker, "open", "schema", {"model": "pool"})).body["data"]
    assert schema["model"]["fields"][0]["name"] == "label" and "claim" in schema["methods"]


async def test_routes_decide_methods_reserved_fields_and_access(env: Env) -> None:  # noqa: F811
    calls = make_calls(env)
    routes = RouteService(lambda: route_work(env.sessions))
    types = DataTypeService(lambda: SqlDataTypeWork(env.sessions), "d1")
    worker = await env.user_actor({"data.submit", "data.read", "data.payload.read", "data.claim"})

    async def call(actor, route, method, body):
        return await calls.call(actor, route, method, body, "1.2.3.4", "r")

    await routes.create(env.admin, route_spec("box"), "r")
    policy = decode_definition({"mode": "content", "scope": "type"})
    created = await types.create(env.admin, "notes", "Notes", policy, "r", 500, "box")
    await types.status(env.admin, created.id, 1, "active", "r")
    first = await call(worker, "box", "create", {"model": "notes", "data": {"x": 1}})
    assert first.body["id"] == 500
    read = (await call(worker, "box", "get", {"model": "notes", "id": 500})).body["data"]
    assert "status" not in read and read["id"] == 500
    for absent in ("claim", "updateState", "stateStats", "batchUpdateState"):
        with pytest.raises(IdentityNotFound):  # unbound methods do not exist on this route
            await call(worker, "box", absent, {"model": "notes", "id": 500, "state": "unused"})
    with pytest.raises(DataValidationError):  # a status filter makes no sense without a status
        await call(worker, "box", "list", {"model": "notes", "status": "used"})
    with pytest.raises(IdentityNotFound):  # a model is only reachable through its own route
        await call(worker, "box", "create", {"model": "pool", "data": {"label": "z"}})
    with pytest.raises(IdentityNotFound):
        await call(worker, "nothere", "create", {"model": "pool", "data": {}})
    overview = (await call(worker, "box", "schema", {})).body["data"]
    assert overview["states"] == [] and [m["code"] for m in overview["models"]] == ["notes"]

    # Anonymous callers are admitted only where the route says so.
    with pytest.raises(IdentityNotFound):
        await call(None, "box", "get", {"model": "notes", "id": 500})
    box = next(r for r in await routes.list(env.admin) if r.spec.code == "box")
    access = {"submit": "public", "claim": "members", "read": "public", "edit": "members"}
    await routes.update(env.admin, box.id, box.revision, route_spec("box", access=access), "r")
    anon = await call(None, "box", "create", {"model": "notes", "data": {"x": 2}})
    assert anon.body["id"] == 501
    seen = (await call(None, "box", "get", {"model": "notes", "id": 500})).body["data"]
    assert seen["x"] == 1  # guests the route admits read any record of its models
    assert (await call(None, "box", "list", {"model": "notes"})).body["data"]["total"] == 2


def test_reserved_codes_cover_every_fixed_first_segment(settings, monkeypatch) -> None:
    from api_platform.bootstrap.app import create_app
    from api_platform.domain.data_routes import RESERVED_ROUTE_CODES

    monkeypatch.setenv("API_DATA_ENABLED", "true")
    monkeypatch.setenv("API_DATA_CLAIMS_ENABLED", "true")
    app = create_app(settings)
    segments = {
        path.split("/")[3]
        for path in (getattr(route, "path", "") for route in app.routes)
        if path.startswith("/api/v1/") and len(path.split("/")) > 4
    }
    segments -= {"{route}"}
    assert segments <= RESERVED_ROUTE_CODES, segments - RESERVED_ROUTE_CODES


async def test_old_result_call_still_reports_through_the_alias(env: Env) -> None:  # noqa: F811
    calls = make_calls(env)
    worker = await env.user_actor()
    await calls.call(worker, "open", "submit", {"model": "pool", "data": {"label": "q"}}, "ip", "r")
    await calls.call(worker, "open", "claim", {"model": "pool"}, "ip", "r")
    done = await calls.call(
        worker, "open", "result", {"model": "pool", "id": 1, "result": "released"}, "ip", "r"
    )
    assert done.status == 200
    assert await env.status_of(await record_id(env, 1)) == "unused"
