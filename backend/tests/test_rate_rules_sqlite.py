"""Limits keyed by IP and open request fields (ADR-048), checked on SQLite."""

import pytest
from test_routes_sqlite import make_calls
from test_status_claims_sqlite import Env, env  # noqa: F401  (pytest fixture import)

from api_platform.application.identity_sessions import AuthenticationRateLimited
from api_platform.domain.data_rules import DataValidationError

SCOPES = {"data.submit", "data.read", "data.payload.read", "data.claim"}


def rule(by, limit, window=60, **extra):
    return {"by": by, "limit": limit, "window": window, **extra}


async def configure(env: Env, fields, rules, **more):  # noqa: F811
    return await env.states.update_settings(
        env.admin,
        env.type_id,
        {
            "open_fields": fields,
            "rate_rules": rules,
            "method_access": {"create": "public", "get": "public", **more},
        },
        "r",
    )


async def test_rules_are_validated(env: Env) -> None:  # noqa: F811
    for fields, rules in (
        (["openid"], [rule(["nope"], 1)]),  # an undeclared field
        (["model"], []),  # a name the methods themselves read
        (["1bad"], []),
        (["a", "a"], []),
        (["a", "b", "c", "d", "e"], []),
        ([], [rule([], 1)]),
        ([], [rule(["ip", "ip"], 1)]),
        ([], [rule(["ip"], 0)]),
        ([], [rule(["ip"], 100001)]),
        ([], [rule(["ip"], 1, window=0)]),
        ([], [rule(["ip"], 1, window=86401)]),
        ([], [rule(["ip"], 1, methods=["nonsense"])]),
        ([], [rule(["ip"], 1, scope="nobody")]),
        ([], [{"by": ["ip"], "limit": 1}]),  # no window
        ([], [rule(["ip"], 1)] * 9),
    ):
        with pytest.raises(DataValidationError):
            await env.states.update_settings(
                env.admin, env.type_id, {"open_fields": fields, "rate_rules": rules}, "r"
            )
    saved = await configure(env, ["openid"], [rule(["ip", "openid"], 5, 3600, methods=["create"])])
    assert saved.open_fields == ["openid"] and saved.rate_rules[0]["window"] == 3600


async def test_field_ip_and_combined_rules_count_separately(env: Env) -> None:  # noqa: F811
    calls = make_calls(env)
    await configure(
        env, ["openid"], [rule(["openid"], 3), rule(["ip"], 4), rule(["ip", "openid"], 1, 3600)]
    )

    async def create(openid, address="1.1.1.1", label="x"):
        body = {"model": "pool", "data": {"label": label}}
        if openid is not None:
            body["openid"] = openid
        return await calls.call(None, "open", "create", body, address, "r")

    assert (await create("u1", label="a")).status == 201
    with pytest.raises(AuthenticationRateLimited):  # the same ip + openid pair, once per hour
        await create("u1", label="b")
    assert (await create("u2", label="c")).status == 201  # another openid on the same address
    assert (await create("u1", "2.2.2.2", label="d")).status == 201  # same openid, other address
    assert (await create("u3", label="e")).status == 201  # the fourth call from this address
    with pytest.raises(AuthenticationRateLimited):  # the address rule: only four per window
        await create("u4", label="f")
    # The window is handed to the limiter, one counter per rule and combination.
    assert sorted(set(env.limiter.windows.values())) == [60, 3600]


async def test_missing_or_malformed_field_is_a_validation_error(env: Env) -> None:  # noqa: F811
    calls = make_calls(env)
    await configure(env, ["openid"], [rule(["openid"], 5)])
    for body in ({}, {"openid": ""}, {"openid": 7}, {"openid": "x" * 129}):
        with pytest.raises(DataValidationError):
            await calls.call(
                None, "open", "create", {"model": "pool", "data": {"label": "a"}, **body}, "ip", "r"
            )
    assert env.limiter.calls == {}  # nothing was counted


async def test_rules_follow_their_methods_and_callers(env: Env) -> None:  # noqa: F811
    calls = make_calls(env)
    worker = await env.user_actor(SCOPES)
    await configure(env, ["openid"], [rule(["openid"], 1, methods=["create"])])

    async def create(who, label):
        return await calls.call(
            who,
            "open",
            "create",
            {"model": "pool", "data": {"label": label}, "openid": "u"},
            "ip",
            "r",
        )

    await create(None, "a")
    with pytest.raises(AuthenticationRateLimited):
        await create(None, "b")
    await create(worker, "c")  # members are not counted by a guests-only rule
    await create(worker, "d")
    for _ in range(3):  # other methods are not covered by the rule
        await calls.call(None, "open", "get", {"model": "pool", "id": 1}, "ip", "r")
    await configure(env, ["openid"], [rule(["openid"], 1, methods=["create"], scope="all")])
    env.limiter.calls.clear()
    await create(worker, "e")
    with pytest.raises(AuthenticationRateLimited):  # ...unless the rule is for everybody
        await create(worker, "f")


async def test_rules_replace_the_single_public_allowance(env: Env) -> None:  # noqa: F811
    calls = make_calls(env)
    await env.states.update_settings(
        env.admin, env.type_id, {"method_access": {"create": "public"}, "public_rate_limit": 1}, "r"
    )
    body = {"model": "pool", "data": {"label": "a"}}
    await calls.call(None, "open", "create", body, "1.1.1.1", "r")
    with pytest.raises(AuthenticationRateLimited):  # the old one-per-minute allowance
        await calls.call(None, "open", "create", {**body, "data": {"label": "b"}}, "1.1.1.1", "r")
    await env.states.update_settings(
        env.admin, env.type_id, {"open_fields": [], "rate_rules": [rule(["ip"], 3)]}, "r"
    )
    for label in "cde":  # now only the rule counts
        await calls.call(None, "open", "create", {**body, "data": {"label": label}}, "9.9.9.9", "r")
