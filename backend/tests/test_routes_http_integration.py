"""Dynamic route calls over real HTTP, PostgreSQL and Redis (ADR-047/048).

The SQLite service tests cover the rules; this file runs the same paths against the real
engines: filters and JSON comparisons, row-locked claiming under concurrency, closed methods
and the Redis-backed limit rules.
"""

import asyncio
from uuid import uuid4

import pytest
from httpx import AsyncClient
from test_auth_http_integration import ORIGIN
from test_auth_http_integration import real_http as real_http
from test_claims_http_integration import claim_api as claim_api
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case

pytestmark = pytest.mark.integration

LABEL_MODEL = {
    "mode": "content",
    "scope": "type",
    "pointers": [],
    "fields": [{"pointer": "/label", "kinds": ["string"], "required": True}],
    "projections": [{"code": "label", "pointer": "/label", "low_sensitivity": True}],
    "canonical_version": "jcs-1",
}


async def make_model(client, headers, prefix: str) -> tuple[str, str]:
    code = f"{prefix}{uuid4().hex[:8]}"
    created = await client.post(
        "/api/v1/data-types",
        headers=headers,
        json={"code": code, "name": code, "definition": LABEL_MODEL},
    )
    assert created.status_code == 201, created.text
    type_id = created.json()["data"]["id"]
    activated = await client.put(
        f"/api/v1/data-types/{type_id}/status",
        headers=headers,
        json={"status": "active", "expected_revision": 1},
    )
    assert activated.status_code == 200, activated.text
    return code, type_id


def anonymous(client) -> AsyncClient:
    """A client on the same application without the signed-in browser's cookies."""
    return AsyncClient(
        transport=client._transport, base_url=str(client.base_url), headers={"Origin": ORIGIN}
    )


async def call(client, headers, method: str, body: dict, route: str = "open"):
    return await client.post(f"/api/v1/{route}/{method}", headers=headers, json=body)


async def settings(client, headers, type_id: str, **changes):
    response = await client.put(
        f"/api/v1/data-types/{type_id}/settings", headers=headers, json=changes
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def test_records_filters_states_and_closed_methods(claim_api):
    client, _, headers, _ = claim_api
    code, type_id = await make_model(client, headers, "pgflow")
    for label in ("Alpha one", "Beta", "alpha two"):
        response = await call(client, headers, "create", {"model": code, "data": {"label": label}})
        assert response.status_code == 201 and response.json()["message"] == "success"
    duplicate = await call(client, headers, "create", {"model": code, "data": {"label": "Beta"}})
    assert duplicate.status_code == 409

    listed = (await call(client, headers, "list", {"model": code, "q": "alpha"})).json()["data"]
    assert listed["total"] == 2 and {i["label"] for i in listed["items"]} == {
        "Alpha one",
        "alpha two",
    }
    exact = (
        await call(client, headers, "list", {"model": code, "where": {"label": "Beta"}})
    ).json()
    assert exact["data"]["total"] == 1
    # A comparison with another JSON type must not fail the query on PostgreSQL.
    other = await call(client, headers, "count", {"model": code, "where": {"label": 5}})
    assert other.status_code == 200 and other.json()["data"]["total"] == 0
    flagged = await call(client, headers, "count", {"model": code, "where": {"label": True}})
    assert flagged.status_code == 200 and flagged.json()["data"]["total"] == 0
    legacy = await client.get(
        "/api/v1/data-records",
        headers=headers,
        params={"type_id": type_id, "where": '{"label": 3.5}', "q": "a", "order": "desc"},
    )
    assert legacy.status_code == 200 and legacy.json()["data"]["total"] == 0
    newest = await client.get(
        "/api/v1/data-records", headers=headers, params={"type_id": type_id, "order": "desc"}
    )
    assert [i["seq"] for i in newest.json()["data"]["items"]] == [3, 2, 1]

    stats = (await call(client, headers, "stateStats", {"model": code})).json()["data"]
    assert stats["unused"] == 3
    marked = await call(client, headers, "updateState", {"model": code, "id": 1, "state": "used"})
    assert marked.status_code == 200
    released = await call(client, headers, "release", {"model": code, "id": 1})
    assert released.status_code == 200
    stats = (await call(client, headers, "stateStats", {"model": code})).json()["data"]
    assert stats["unused"] == 3

    # A closed method answers 404 to everybody, managers included, and can be reopened.
    await settings(client, headers, type_id, method_access={"count": "closed", "delete": "closed"})
    assert (await call(client, headers, "count", {"model": code})).status_code == 404
    assert (await call(client, headers, "delete", {"model": code, "id": 1})).status_code == 404
    assert (await call(client, headers, "list", {"model": code})).status_code == 200
    await settings(client, headers, type_id, method_access={})
    assert (await call(client, headers, "count", {"model": code})).status_code == 200


async def test_concurrent_claims_never_return_the_same_record(claim_api):
    client, _, headers, _ = claim_api
    code, _ = await make_model(client, headers, "pgrace")
    for number in range(5):
        response = await call(
            client, headers, "create", {"model": code, "data": {"label": f"row {number}"}}
        )
        assert response.status_code == 201
    results = await asyncio.gather(
        *(call(client, headers, "claim", {"model": code}) for _ in range(8))
    )
    assert all(r.status_code == 200 for r in results)
    claimed = [r.json()["data"]["id"] for r in results if r.json().get("data")]
    assert sorted(claimed) == [1, 2, 3, 4, 5]  # every record once, nobody twice
    assert sum(r.json()["message"] == "no_data" for r in results) == 3
    stats = (await call(client, headers, "stateStats", {"model": code})).json()["data"]
    assert stats["unused"] == 0 and stats["used"] == 5


async def test_open_field_rules_count_in_real_redis(claim_api):
    client, _, headers, _ = claim_api
    code, type_id = await make_model(client, headers, "pglimit")
    saved = await settings(
        client,
        headers,
        type_id,
        method_access={"create": "public"},
        open_fields=["openid"],
        rate_rules=[
            {"by": ["openid"], "window": 60, "limit": 2, "methods": ["create"], "scope": "guests"},
            {"by": ["ip"], "window": 3600, "limit": 50, "methods": [], "scope": "guests"},
        ],
    )
    assert saved["open_fields"] == ["openid"] and len(saved["rate_rules"]) == 2

    visitor = anonymous(client)

    async def guest(openid, label):
        body = {"model": code, "data": {"label": label}}
        if openid is not None:
            body["openid"] = openid
        return await visitor.post("/api/v1/open/create", json=body)

    assert (await guest("u1", "a")).status_code == 201
    assert (await guest("u1", "b")).status_code == 201
    third = await guest("u1", "c")
    assert third.status_code == 429
    assert (await guest("u2", "d")).status_code == 201  # another open field value
    assert (await guest(None, "e")).status_code == 422  # a rule needs the field
    # Members are outside a guests-only rule.
    member = await call(client, headers, "create", {"model": code, "data": {"label": "m"}})
    assert member.status_code == 201
    # Reading is not public, so a guest never reaches the rules for it.
    assert (await visitor.post("/api/v1/open/list", json={"model": code})).status_code == 404
