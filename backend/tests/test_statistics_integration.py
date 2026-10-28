"""Actual PostgreSQL aggregates, credentials, concurrent snapshots and timeout cleanup."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from test_auth_http_integration import real_http as real_http
from test_claims_http_integration import claim_api as claim_api
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case

from api_platform.application.data_statistics import StatisticFilter
from api_platform.infrastructure.claim_schema import data_claim_requests, data_publications
from api_platform.infrastructure.data_schema import data_records
from api_platform.infrastructure.data_statistics import SqlStatisticRepository, statistic_query
from api_platform.infrastructure.identity_schema import security_audit_events

pytestmark = pytest.mark.integration

RETIRED = (
    "Publication statistics were retired with the publish step (ADR-042); records and claims "
    "statistics are covered by test_statistics_http.py and the unit tests."
)


def window(type_id=None):
    now = datetime.now(UTC)
    result = dict(
        created_from=(now - timedelta(days=7)).isoformat(),
        created_to=(now + timedelta(days=1)).isoformat(),
    )
    if type_id:
        result["type_id"] = type_id
    return result


async def facts(case):
    async with case["factory"]() as session:
        return [
            await session.scalar(sa.select(sa.func.count()).select_from(table))
            for table in (
                data_records,
                data_publications,
                data_claim_requests,
                security_audit_events,
            )
        ]


@pytest.mark.skip(reason=RETIRED)
async def test_actual_counts_replay_zero_windows_and_reads_do_not_write(claim_api):
    client, case, headers, type_id = claim_api
    params = window(type_id)
    for kind, counts in [
        ("records", dict(total=1)),
        ("publications", dict(total=1, published=1, withdrawn=0)),
        ("claims", dict(total=0, allocated=0, no_candidate=0)),
    ]:
        response = await client.get(
            f"/api/v1/data-statistics/{kind}", headers=headers, params=params
        )
        assert response.status_code == 200 and response.json()["data"]["counts"] == counts
    body = dict(type_id=type_id, request_id=str(uuid4()))
    assert (await client.post("/api/v1/data-claims", headers=headers, json=body)).status_code == 201
    assert (await client.post("/api/v1/data-claims", headers=headers, json=body)).status_code == 200
    assert (
        await client.post(
            "/api/v1/data-claims",
            headers=headers,
            json=dict(type_id=type_id, request_id=str(uuid4())),
        )
    ).status_code == 201
    before = await facts(case)
    response = await client.get("/api/v1/data-statistics/claims", headers=headers, params=params)
    assert response.json()["data"]["counts"] == dict(total=2, allocated=1, no_candidate=1)
    assert response.json()["data"]["scope"] == "self"
    for kind in ("records", "publications", "claims"):
        response = await client.get(
            f"/api/v1/data-statistics/{kind}",
            headers=headers,
            params=params | {"type_id": str(uuid4())},
        )
        assert response.status_code == 200 and set(response.json()["data"]["counts"].values()) == {
            0
        }
    row = (await client.get("/api/v1/data-records", headers=headers)).json()["data"]["items"][0]
    created = datetime.fromisoformat(row["created_at"])
    for end, expected in [(created, 0), (created + timedelta(microseconds=1), 1)]:
        response = await client.get(
            "/api/v1/data-statistics/records",
            headers=headers,
            params=dict(
                created_from=(created - timedelta(seconds=1)).isoformat(),
                created_to=end.isoformat(),
            ),
        )
        assert response.json()["data"]["counts"]["total"] == expected
    assert await facts(case) == before
    filters = StatisticFilter(
        datetime.fromisoformat(params["created_from"]),
        datetime.fromisoformat(params["created_to"]),
        UUID(type_id),
    )
    async with case["factory"]() as session:
        # Inspect the actual parameterized plan without printing SQL or parameter values.
        statement = statistic_query("records", filters, None)
        compiled = statement.compile(
            dialect=session.bind.dialect, compile_kwargs={"literal_binds": True}
        )
        plan = (
            await session.execute(sa.text("EXPLAIN (FORMAT JSON) " + str(compiled)))
        ).scalar_one()
        assert isinstance(plan, list) and "Plan" in plan[0]


@pytest.mark.skip(reason=RETIRED)
async def test_machine_exact_scope_owner_isolation_and_superadmin_claims_are_self(claim_api):
    client, case, headers, type_id = claim_api
    created = await client.post(
        "/api/v1/users",
        headers=headers,
        json=dict(
            username="statistics_machine", display_name="Statistics machine", role_code="api_user"
        ),
    )
    assert created.status_code == 201
    machine = created.json()["data"]["id"]
    token_ids = []

    async def token(scopes):
        response = await client.post(
            f"/api/v1/users/{machine}/tokens",
            headers=headers,
            json=dict(name="Statistics fixture", scopes=scopes),
        )
        assert response.status_code == 201
        token_ids.append(response.json()["data"]["id"])
        return {"Authorization": "Bearer " + response.json()["data"]["token"]}

    write = await token(["data.submit"])
    read = await token(["data.submit", "data.read", "data.claim", "data.claim.read"])
    response = await client.post(
        "/api/v1/data-records",
        headers=write,
        json=dict(
            type_id=type_id,
            submission_id=str(uuid4()),
            payload={"secret": "synthetic-statistics-machine"},
        ),
    )
    assert response.status_code == 201
    params = window(type_id)
    assert (
        await client.get("/api/v1/data-statistics/records", headers=write, params=params)
    ).status_code == 403
    assert (
        await client.get("/api/v1/data-statistics/claims", headers=write, params=params)
    ).status_code == 403
    own = await client.get("/api/v1/data-statistics/records", headers=read, params=params)
    assert own.status_code == 200 and own.json()["data"]["counts"] == dict(total=1)
    assert own.json()["data"]["scope"] == "self"
    assert (
        await client.get(
            "/api/v1/data-statistics/records",
            headers=read,
            params=params | {"owner_id": str(case["user"])},
        )
    ).status_code == 403
    all_rows = await client.get("/api/v1/data-statistics/records", headers=headers, params=params)
    assert (
        all_rows.json()["data"]["counts"] == dict(total=2)
        and all_rows.json()["data"]["scope"] == "all"
    )
    narrowed = await client.get(
        "/api/v1/data-statistics/records", headers=headers, params=params | {"owner_id": machine}
    )
    assert (
        narrowed.json()["data"]["counts"] == dict(total=1)
        and narrowed.json()["data"]["scope"] == "self"
    )
    assert (
        await client.get("/api/v1/data-statistics/publications", headers=read, params=params)
    ).status_code == 403
    assert (
        await client.post(
            "/api/v1/data-claims", headers=read, json=dict(type_id=type_id, request_id=str(uuid4()))
        )
    ).status_code == 201
    assert (await client.get("/api/v1/data-statistics/claims", headers=read, params=params)).json()[
        "data"
    ]["counts"]["allocated"] == 1
    assert (
        await client.get("/api/v1/data-statistics/claims", headers=headers, params=params)
    ).json()["data"]["counts"]["total"] == 0
    assert (
        await client.delete(f"/api/v1/users/{machine}/tokens/{token_ids[-1]}", headers=headers)
    ).status_code == 200
    assert (
        await client.get("/api/v1/data-statistics/records", headers=read, params=params)
    ).status_code == 401


@pytest.mark.skip(reason=RETIRED)
async def test_concurrent_publication_counts_are_one_snapshot(claim_api):
    client, _, headers, type_id = claim_api
    row = (await client.get("/api/v1/data-publications", headers=headers)).json()["data"]["items"][
        0
    ]
    params = window(type_id)

    async def toggle():
        for expected in range(1, 9):
            response = await client.put(
                f"/api/v1/data-publications/{row['record_id']}",
                headers=headers,
                json=dict(
                    expected_revision=expected, status="withdrawn" if expected % 2 else "published"
                ),
            )
            assert response.status_code == 200

    async def observe():
        for _ in range(12):
            response = await client.get(
                "/api/v1/data-statistics/publications", headers=headers, params=params
            )
            assert response.status_code == 200
            counts = response.json()["data"]["counts"]
            assert counts["total"] == counts["published"] + counts["withdrawn"] == 1
            assert datetime.fromisoformat(
                response.json()["data"]["as_of"]
            ).utcoffset() == timedelta(0)

    await asyncio.gather(toggle(), observe())


@pytest.mark.skip(reason=RETIRED)
async def test_sql_timeout_is_safe_and_connection_released(claim_api, monkeypatch):
    client, case, headers, _ = claim_api
    before = await facts(case)

    async def timeout(self, *_):
        await self._work.session.execute(sa.text("SET LOCAL statement_timeout = '20ms'"))
        await self._work.session.execute(sa.text("SELECT pg_sleep(0.2)"))
        raise AssertionError("Expected PostgreSQL timeout")

    with monkeypatch.context() as patch:
        patch.setattr(SqlStatisticRepository, "aggregate", timeout)
        response = await client.get(
            "/api/v1/data-statistics/records", headers=headers, params=window()
        )
        assert (
            response.status_code == 503
            and response.json()["data"]["error_code"] == "DATA_UNAVAILABLE"
        )
        assert "pg_sleep" not in response.text and response.headers["cache-control"] == "no-store"
    assert (
        await client.get("/api/v1/data-statistics/records", headers=headers, params=window())
    ).status_code == 200
    assert await facts(case) == before
