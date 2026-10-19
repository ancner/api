"""Full API credential/scoping pipeline for encrypted record submission."""

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from test_auth_http_integration import real_http as real_http
from test_data_foundation import keys
from test_data_type_http_integration import prepare
from test_identity_security import key_pair as key_pair
from test_identity_security import signer as signer
from test_login_integration import login_case as login_case

from api_platform.bootstrap.data_record_operations import ComposedRecordOperations
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer
from api_platform.infrastructure.data_schema import data_records
from api_platform.infrastructure.identity_schema import roles, users
from api_platform.infrastructure.token_limiter import RedisTokenLimiter
from api_platform.presentation.data_records import router

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    "role,metadata_scope,payload_scope",
    [("super_admin", "all", "all"), ("admin", "all", "self"), ("user", "self", "self")],
)
async def test_live_jwt_profile_advertises_current_data_boundaries(
    real_http, identity_engine, role, metadata_scope, payload_scope
):
    client, case, headers = await prepare(real_http)
    # Assign the test subject's current human role; the existing JWT must read current grants.
    async with identity_engine.begin() as connection:
        role_id = await connection.scalar(sa.select(roles.c.id).where(roles.c.code == role))
        await connection.execute(
            users.update().where(users.c.id == case["user"]).values(role_id=role_id)
        )
    response = await client.get("/api/v1/me", headers=headers)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["role"] == role
    assert data["ranges"]["data.read"] == [metadata_scope]
    assert data["ranges"]["data.payload.read"] == [payload_scope]
    assert data["ranges"]["data.submit"] == ["self"]
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers


async def test_real_jwt_and_submit_only_token_reject_duplicates_without_secret_echo(
    real_http, identity_engine
):
    client, case, headers = await prepare(real_http)
    app = real_http[3]
    resources = replace(app.state.resources, data=AeadDataProtector(keys(), JcsCanonicalizer()))
    app.state.data_records = ComposedRecordOperations(resources, app.state.data_types)
    app.include_router(router)
    assert (
        await client.post(
            "/api/v1/auth/reauthenticate", headers=headers, json={"password": case["password"]}
        )
    ).status_code == 200
    created = await client.post(
        "/api/v1/data-types",
        headers=headers,
        json={
            "code": "accounts",
            "name": "Accounts",
            "definition": {"mode": "content", "scope": "owner"},
        },
    )
    type_id = created.json()["data"]["id"]
    assert (
        await client.put(
            f"/api/v1/data-types/{type_id}/status",
            headers=headers,
            json={"status": "active", "expected_revision": 1},
        )
    ).status_code == 200
    body = {
        "type_id": type_id,
        "submission_id": str(uuid4()),
        "payload": {"password": "synthetic-sensitive-value"},
    }
    first = await client.post("/api/v1/data-records", headers=headers, json=body)
    assert first.status_code == 201 and first.json()["data"]["owner_id"] == str(case["user"])
    assert "synthetic-sensitive" not in first.text
    repeated = await client.post("/api/v1/data-records", headers=headers, json=body)
    assert (
        repeated.status_code == 409
        and repeated.json()["data"]["error_code"] == "DATA_SUBMISSION_CONFLICT"
    )
    record_id = first.json()["data"]["id"]
    recovered = await client.get(
        "/api/v1/data-records", headers=headers, params={"submission_id": body["submission_id"]}
    )
    assert recovered.status_code == 200 and recovered.json()["data"]["total"] == 1
    assert recovered.json()["data"]["items"][0]["id"] == record_id
    assert "synthetic-sensitive" not in recovered.text
    original = await client.get(f"/api/v1/data-records/{record_id}/payload", headers=headers)
    assert original.status_code == 200 and original.json()["data"] == body["payload"]
    assert original.headers["cache-control"] == "no-store" and "set-cookie" not in original.headers
    ids = []
    try:
        for scope, expected in (("profile.read", 403), ("data.submit", 201)):
            issued = await client.post(
                f"/api/v1/users/{case['user']}/tokens",
                headers=headers,
                json={"name": "Submit fixture", "scopes": [scope]},
            )
            assert issued.status_code == 201
            token = issued.json()["data"]
            ids.append(UUID(token["id"]))
            response = await client.post(
                "/api/v1/data-records",
                headers={"Authorization": "Bearer " + token["token"]},
                json={
                    **body,
                    "submission_id": str(uuid4()),
                    "payload": {"password": "other-synthetic"},
                },
            )
            assert response.status_code == expected
            assert (
                "set-cookie" not in response.headers
                and response.headers["cache-control"] == "no-store"
            )
            assert (
                await client.get(
                    "/api/v1/data-records", headers={"Authorization": "Bearer " + token["token"]}
                )
            ).status_code == 403
        for scope, listing, payload_status in (
            ("data.read", 200, 403),
            ("data.payload.read", 403, 200),
        ):
            issued = await client.post(
                f"/api/v1/users/{case['user']}/tokens",
                headers=headers,
                json={"name": "Read fixture", "scopes": [scope]},
            )
            assert issued.status_code == 201
            token = issued.json()["data"]
            ids.append(UUID(token["id"]))
            token_headers = {"Authorization": "Bearer " + token["token"]}
            listing_response = await client.get("/api/v1/data-records", headers=token_headers)
            assert listing_response.status_code == listing
            assert (
                await client.get(f"/api/v1/data-records/{record_id}", headers=token_headers)
            ).status_code == listing
            if listing == 200:
                assert listing_response.json()["data"]["total"] == 2
                assert "synthetic-sensitive" not in listing_response.text
            payload_response = await client.get(
                f"/api/v1/data-records/{record_id}/payload", headers=token_headers
            )
            assert payload_response.status_code == payload_status
            assert payload_response.headers["cache-control"] == "no-store"
            assert "set-cookie" not in payload_response.headers
            if payload_status == 200:
                assert payload_response.json()["data"] == body["payload"]
            assert (
                await client.delete(
                    f"/api/v1/users/{case['user']}/tokens/{token['id']}", headers=headers
                )
            ).status_code == 200
            assert (
                await client.get("/api/v1/data-records", headers=token_headers)
            ).status_code == 401
    finally:
        if ids:
            await case["redis"].delete(*(RedisTokenLimiter.key(value) for value in ids))
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_records)) == 2
