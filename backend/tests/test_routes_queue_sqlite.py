"""R3: renamed states, claim leases, keyword search, cursor export and manager import.

Same SQLite-stack caveat as the sibling route tests; the lease sweep and the latest-claimer
rule are plain conditional UPDATE/SELECT statements shared with PostgreSQL.
"""

from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from test_routes_sqlite import make_calls, route_spec
from test_status_claims_sqlite import Env, env  # noqa: F401  (pytest fixture import)

from api_platform.application.data_routes import RouteService
from api_platform.application.data_types import DataTypeService
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import IdentityForbidden, IdentityNotFound
from api_platform.domain.data_definition import decode_definition
from api_platform.domain.data_routes import (
    PRESETS,
    QUEUE_STATES,
    default_states,
    validate_route,
)
from api_platform.domain.data_rules import DataValidationError
from api_platform.infrastructure.data_routes import route_work
from api_platform.infrastructure.data_types import SqlDataTypeWork

LABEL_MODEL = {
    "mode": "content",
    "scope": "type",
    "pointers": [],
    "fields": [{"pointer": "/label", "kinds": ["string"], "required": True}],
    "projections": [{"code": "label", "pointer": "/label", "low_sensitivity": True}],
    "canonical_version": "jcs-1",
}
SCOPES = {"data.submit", "data.read", "data.payload.read", "data.claim"}


def queue_spec(**changes: object):
    preset = PRESETS["queue"]
    fields: dict[str, object] = {
        "preset": "queue",
        "status": True,
        "claimable": True,
        "methods": (*preset.methods, "search", "export", "import"),
        "states": QUEUE_STATES,
        "lease_seconds": 30,
    }
    fields.update(changes)
    return route_spec("jobs", name="任务队列", **fields)


def test_state_names_and_lease_rules() -> None:
    validate_route(queue_spec())
    validate_route(route_spec("plain", status=True, states=default_states()))
    renamed = {**QUEUE_STATES, "used": {"code": "pending", "label": "处理中"}}  # duplicate code
    missing = {k: v for k, v in QUEUE_STATES.items() if k != "disabled"}
    bad_code = {**QUEUE_STATES, "used": {"code": "Bad Code", "label": "处理中"}}
    long_label = {**QUEUE_STATES, "used": {"code": "busy", "label": "x" * 21}}
    for bad in (
        {"states": renamed},
        {"states": missing},
        {"states": bad_code},
        {"states": long_label},
        {"lease_seconds": 5},  # shorter than the minimum
        {"lease_seconds": 10**7},
        {"claimable": False, "methods": ("create", "updateState")},  # a lease needs claiming
    ):
        with pytest.raises(DataValidationError):
            validate_route(queue_spec(**bad))
    assert queue_spec().state_code("succeeded") == "done"
    assert queue_spec().base_state("failed") == "disabled"
    assert queue_spec().base_state("succeeded") is None  # the route calls it "done"


async def queue_env(env: Env):  # noqa: F811
    routes = RouteService(lambda: route_work(env.sessions))
    types = DataTypeService(lambda: SqlDataTypeWork(env.sessions), "d1")
    route = await routes.create(env.admin, queue_spec(), "r")
    created = await types.create(
        env.admin, "jobs_items", "Jobs", decode_definition(LABEL_MODEL), "r", 1, "jobs"
    )
    await types.status(env.admin, created.id, 1, "active", "r")
    return make_calls(env), route, created.id


async def backdate_claims(env: Env, type_id, minutes: int = 60) -> None:  # noqa: F811
    old = datetime.now(UTC) - timedelta(minutes=minutes)
    async with env.sessions() as session, session.begin():
        await session.execute(
            sa.text(
                "update data_record_states set last_claimed_at = :t where type_id = :id"
                " and status = 'used'"
            ),
            {"t": old, "id": type_id.hex},
        )


async def test_queue_route_uses_its_own_state_names_and_returns_stale_claims(env: Env) -> None:  # noqa: F811
    calls, _route, type_id = await queue_env(env)
    producer = await env.user_actor(SCOPES)
    first = await env.user_actor(SCOPES)
    second = await env.user_actor(SCOPES)

    async def call(method, body, who=producer):
        return await calls.call(who, "jobs", method, {"model": "jobs_items", **body}, "ip", "r")

    for name in ("a", "b", "c"):
        await call("create", {"data": {"label": name}})
    assert (await call("stateStats", {})).body["data"] == {
        "pending": 3,
        "processing": 0,
        "failed": 0,
        "done": 0,
    }
    schema = (await call("schema", {})).body["data"]
    assert [s["code"] for s in schema["states"]] == ["pending", "processing", "failed", "done"]
    assert schema["lease_seconds"] == 30

    claimed = await call("claim", {}, first)
    assert claimed.body["data"] == {"id": 1, "label": "a"}
    row = (await call("get", {"id": 1})).body["data"]
    assert row["status"] == "processing"  # the route's name, not the stored one
    assert [
        r["id"] for r in (await call("list", {"status": "processing"})).body["data"]["items"]
    ] == [1]
    for wrong in ("used", "succeeded"):  # the stored names are not this route's names
        with pytest.raises(DataValidationError):
            await call("list", {"status": wrong})

    # the worker finishes #1; #2 is claimed and then abandoned
    assert (await call("updateState", {"id": 1, "state": "done"}, first)).status == 200
    assert (await call("get", {"id": 1})).body["data"]["status"] == "done"
    abandoned = await call("claim", {}, first)
    assert abandoned.body["data"]["id"] == 2
    await backdate_claims(env, type_id)  # the lease (30 s) ran out long ago

    # the next claim sweeps it back to "pending" and hands it to someone else
    again = await call("claim", {}, second)
    assert again.body["data"] == {"id": 2, "label": "b"}
    # the first worker may no longer report on it: it belongs to the new claimer
    with pytest.raises(IdentityNotFound):
        await call("updateState", {"id": 2, "state": "done"}, first)
    assert (await call("updateState", {"id": 2, "state": "done"}, second)).status == 200
    assert (await call("stateStats", {})).body["data"] == {
        "pending": 1,
        "processing": 0,
        "failed": 0,
        "done": 2,
    }
    # a claimer may give work back; managers may mark it failed
    third = await call("claim", {}, first)
    assert third.body["data"]["id"] == 3
    await call("release", {"id": 3}, first)
    assert (await call("get", {"id": 3})).body["data"]["status"] == "pending"
    failed = await call("updateState", {"id": 3, "state": "failed"}, env.admin)
    assert failed.status == 200
    with pytest.raises(IdentityForbidden):
        await call("updateState", {"id": 3, "state": "failed"}, second)


async def test_keyword_search_export_cursor_and_import(env: Env) -> None:  # noqa: F811
    calls, _route, _type_id = await queue_env(env)
    producer = await env.user_actor(SCOPES)

    async def call(method, body, who=producer):
        return await calls.call(who, "jobs", method, {"model": "jobs_items", **body}, "ip", "r")

    names = ["Alice", "bob_2", "50% off", "张三", "alice again"]
    for name in names:
        await call("create", {"data": {"label": name}})

    def found(result):
        return [r["label"] for r in result.body["data"]["items"]]

    assert sorted(found(await call("search", {"q": "ali"}))) == ["Alice", "alice again"]
    assert found(await call("search", {"q": "张"})) == ["张三"]
    assert found(await call("search", {"q": "50%"})) == ["50% off"]  # % is not a wildcard
    assert found(await call("search", {"q": "b_b"})) == []  # nor is _
    assert (await call("search", {"q": "zzz"})).body["data"]["total"] == 0
    for bad in ({}, {"q": ""}, {"q": "x" * 101}):
        with pytest.raises(DataValidationError):
            await call("search", bad)

    # export walks the whole model in record-number order, a few at a time
    seen, after = [], 0
    while after is not None:
        page = (await call("export", {"limit": 2, "after": after})).body["data"]
        assert len(page["items"]) <= 2
        seen += [(r["id"], r["label"]) for r in page["items"]]
        after = page["next_after"]
    assert seen == [(i + 1, n) for i, n in enumerate(names)]

    # import is for managers: duplicates are skipped and counted, bad rows are reported
    with pytest.raises(IdentityForbidden):
        await call("import", {"items": [{"label": "x"}]})
    with pytest.raises(AuthenticationFailed):
        await call("import", {"items": [{"label": "x"}]}, None)
    done = await call(
        "import",
        {"items": [{"label": "Alice"}, {"label": "new one"}, {"nolabel": 1}, {"label": "new two"}]},
        env.admin,
    )
    assert (done.body["created"], done.body["duplicates"]) == (2, 1)
    assert done.body["ids"] == [6, 7]
    assert done.body["failed"] == [{"index": 2, "error": "VALIDATION_FAILED"}]
    with pytest.raises(DataValidationError):
        await call("import", {"items": [{"label": str(i)} for i in range(201)]}, env.admin)
    strict = await call(
        "import", {"items": [{"label": "Alice"}], "skip_duplicates": False}, env.admin
    )
    assert strict.body["failed"] == [{"index": 0, "error": "DATA_DUPLICATE"}]
