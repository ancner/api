"""Who may call each method is chosen per data model (ADR-047), checked on SQLite."""

from uuid import uuid4

import pytest
from test_routes_sqlite import make_calls
from test_status_claims_sqlite import Env, env  # noqa: F401  (pytest fixture import)

from api_platform.application.data_states import effective_access
from api_platform.application.data_types import DataActor
from api_platform.application.identity_tokens import IdentityForbidden, IdentityNotFound
from api_platform.domain.data_rules import DataValidationError
from api_platform.infrastructure.token_security import CredentialTokenSecurity
from api_platform.presentation.data_states import settings_summary

SCOPES = {"data.submit", "data.read", "data.payload.read", "data.claim"}


async def test_method_access_validation_and_precedence(env: Env) -> None:  # noqa: F811
    for bad in (
        {"method_access": {"delete": "public"}},  # delete-type methods are managers only
        {"method_access": {"nonsense": "public"}},
        {"method_access": {"create": "everyone"}},
        {"method_access": ["create"]},
    ):
        with pytest.raises(DataValidationError):
            await env.states.update_settings(env.admin, env.type_id, bad, "r")

    base = await env.states.get_settings(env.admin, env.type_id)
    assert effective_access(base, "create") == "members"  # the route default
    legacy = await env.states.update_settings(env.admin, env.type_id, {"submit_access": "key"}, "r")
    assert effective_access(legacy, "create") == "key"  # the older group choice still applies
    assert effective_access(legacy, "claim") == "members"
    own = await env.states.update_settings(
        env.admin, env.type_id, {"method_access": {"create": "public", "list": "key"}}, "r"
    )
    assert effective_access(own, "create") == "public"  # a method's own choice wins
    assert effective_access(own, "batchCreate") == "key"  # ...and only for that method
    assert effective_access(own, "list") == "key"
    assert effective_access(own, "get") == "members"
    summary = settings_summary(own)
    assert summary["method_access"] == {"create": "public", "list": "key"}
    effective = summary["effective_access"]
    assert effective["create"] == "public" and effective["get"] == "members"  # type: ignore[index]
    assert "delete" not in effective and "batchUpdateState" not in effective  # type: ignore[operator]


async def test_each_method_is_gated_by_its_own_mode(env: Env) -> None:  # noqa: F811
    calls = make_calls(env)
    worker = await env.user_actor(SCOPES)

    async def call(method, body, who=worker):
        return await calls.call(who, "open", method, {"model": "pool", **body}, "ip", "r")

    await call("create", {"data": {"label": "a"}})
    await call("create", {"data": {"label": "b"}})
    # Nothing is open by default: anonymous callers are turned away from every method.
    for method, body in (("create", {"data": {"label": "x"}}), ("get", {"id": 1}), ("claim", {})):
        with pytest.raises(IdentityNotFound):
            await call(method, body, None)

    await env.states.update_settings(
        env.admin,
        env.type_id,
        {"method_access": {"create": "public", "get": "public", "claim": "public"}},
        "r",
    )
    assert (await call("create", {"data": {"label": "anon"}}, None)).body["id"] == 3
    assert (await call("get", {"id": 1}, None)).body["data"]["label"] == "a"
    assert (await call("claim", {}, None)).body["data"]["label"] == "a"
    # Every other method keeps its own (closed) mode.
    for method, body in (
        ("list", {}),
        ("count", {}),
        ("stateStats", {}),
        ("updateState", {"id": 1, "state": "succeeded"}),
        ("release", {"id": 1}),
        ("batchCreate", {"data": [{"label": "z"}]}),
    ):
        with pytest.raises(IdentityNotFound):
            await call(method, body, None)

    # Closing one method again leaves the others as they were.
    await env.states.update_settings(
        env.admin, env.type_id, {"method_access": {"get": "public", "claim": "public"}}, "r"
    )
    with pytest.raises(IdentityNotFound):
        await call("create", {"data": {"label": "late"}}, None)
    assert (await call("get", {"id": 2}, None)).status == 200


async def test_key_holders_follow_the_method_mode_too(env: Env) -> None:  # noqa: F811
    calls = make_calls(env)
    worker = await env.user_actor(SCOPES)
    await calls.call(worker, "open", "create", {"model": "pool", "data": {"label": "a"}}, "ip", "r")
    issued = await env.keys.issue(
        env.admin,
        env.type_id,
        "partner",
        frozenset({"data.submit", "data.read", "data.payload.read", "data.claim"}),
        7,
        "r",
    )
    holder = DataActor(
        issued.metadata.user_id,
        issued.metadata.id,
        token=True,
        digest=CredentialTokenSecurity().parse(issued.token).digest,
    )

    async def call(method, body):
        return await calls.call(holder, "open", method, {"model": "pool", **body}, "ip", "r")

    # Default "members": a key opens nothing until the model says so, method by method.
    for method, body in (("get", {"id": 1}), ("claim", {}), ("create", {"data": {"label": "k"}})):
        with pytest.raises(IdentityForbidden):
            await call(method, body)
    await env.states.update_settings(
        env.admin, env.type_id, {"method_access": {"get": "key", "claim": "key"}}, "r"
    )
    assert (await call("get", {"id": 1})).body["data"]["label"] == "a"
    assert (await call("claim", {})).body["data"]["id"] == 1
    with pytest.raises(IdentityForbidden):  # create was not opened for keys
        await call("create", {"data": {"label": "k"}})
    # Members are never locked out by a model's choices.
    assert (await calls.call(worker, "open", "list", {"model": "pool"}, "ip", "r")).status == 200


async def test_the_route_list_of_models_needs_a_credential(env: Env) -> None:  # noqa: F811
    from api_platform.application.identity_sessions import AuthenticationFailed

    calls = make_calls(env)
    with pytest.raises(AuthenticationFailed):
        await calls.call(None, "open", "schema", {}, "ip", "r")


async def test_route_level_access_moves_onto_the_models_once(env: Env) -> None:  # noqa: F811
    import sqlalchemy as sa

    from api_platform.application.data_routes import RouteService
    from api_platform.dev.schema import _move_route_access_to_models
    from api_platform.domain.data_routes import RouteSpec
    from api_platform.infrastructure.data_routes import route_work
    from api_platform.infrastructure.data_schema import data_routes

    routes = RouteService(lambda: route_work(env.sessions))
    built_in = next(r for r in await routes.list(env.admin) if r.spec.code == "open")
    open_spec = RouteSpec(
        **{
            **built_in.spec.__dict__,
            "access": {"submit": "public", "claim": "members", "read": "key", "edit": "members"},
        }
    )
    await routes.update(env.admin, built_in.id, built_in.revision, open_spec, "r")
    # The model already chose for the whole "claim" group; its choice stays as it was.
    await env.states.update_settings(env.admin, env.type_id, {"claim_access": "key"}, "r")

    async with env.engine.begin() as connection:
        await _move_route_access_to_models(connection)

    settings = await env.states.get_settings(env.admin, env.type_id)
    assert settings.method_access["create"] == "public"  # was open through the route
    assert settings.method_access["list"] == "key"
    assert "claim" not in settings.method_access  # the model's own group choice wins
    assert effective_access(settings, "claim") == "key"
    async with env.sessions() as session:
        access = await session.scalar(
            sa.select(data_routes.c.access).where(data_routes.c.code == "open")
        )
    assert set(access.values()) == {"members"}  # the route is back to the closed default


async def test_a_closed_method_cannot_be_called_by_anyone(env: Env) -> None:  # noqa: F811
    calls = make_calls(env)
    worker = await env.user_actor(SCOPES)

    async def call(method, body, who):
        return await calls.call(who, "open", method, {"model": "pool", **body}, "ip", "r")

    for bad in (
        {"method_access": {"delete": "members"}},  # managers-only methods can only be closed
        {"method_access": {"nonsense": "closed"}},
    ):
        with pytest.raises(DataValidationError):
            await env.states.update_settings(env.admin, env.type_id, bad, "r")

    await call("create", {"data": {"label": "a"}}, worker)
    saved = await env.states.update_settings(
        env.admin,
        env.type_id,
        {"method_access": {"create": "closed", "get": "public", "delete": "closed"}},
        "r",
    )
    assert effective_access(saved, "create") == "closed"
    assert settings_summary(saved)["method_access"]["create"] == "closed"  # type: ignore[index]
    # Switched off for everybody: members, managers and anonymous callers alike.
    for who in (worker, env.admin, None):
        with pytest.raises(IdentityNotFound):
            await call("create", {"data": {"label": "b"}}, who)
        with pytest.raises(IdentityNotFound):
            await call("delete", {"id": 1}, who)
    # Other methods are unaffected, and the choice can be undone.
    assert (await call("get", {"id": 1}, None)).body["data"]["label"] == "a"
    await env.states.update_settings(env.admin, env.type_id, {"method_access": {}}, "r")
    assert (await call("create", {"data": {"label": "c"}}, worker)).body["id"] == 2


async def test_the_older_submit_claim_and_result_calls_honour_closed(env: Env) -> None:  # noqa: F811
    worker = await env.user_actor(SCOPES)
    await env.records.submit(worker, env.type_id, uuid4(), {"label": "a"}, "req")
    claim, _ = await env.claims.allocate(worker, env.type_id, uuid4(), "req")
    await env.states.update_settings(
        env.admin,
        env.type_id,
        {"method_access": {"create": "closed", "claim": "closed", "updateState": "closed"}},
        "r",
    )
    with pytest.raises(IdentityNotFound):
        await env.records.submit(worker, env.type_id, uuid4(), {"label": "b"}, "req")
    with pytest.raises(IdentityNotFound):
        await env.claims.allocate(worker, env.type_id, uuid4(), "req")
    with pytest.raises(IdentityNotFound):
        await env.claims.report(worker, claim.id, "succeeded", "req")
    # Opening them again restores the older calls.
    await env.states.update_settings(env.admin, env.type_id, {"method_access": {}}, "r")
    await env.records.submit(worker, env.type_id, uuid4(), {"label": "c"}, "req")
