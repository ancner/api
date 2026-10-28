"""The admin data list filters (route, status, time, keyword, field values, order) on SQLite."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import sqlalchemy as sa
from test_routes_queue_sqlite import LABEL_MODEL, SCOPES, queue_spec
from test_routes_sqlite import route_spec
from test_status_claims_sqlite import RING, Env, env  # noqa: F401  (pytest fixture import)

from api_platform.application.data_queries import RecordFilter, RecordQueryService
from api_platform.application.data_routes import RouteService
from api_platform.application.data_types import DataTypeService
from api_platform.domain.data_definition import decode_definition
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer, decode_payload
from api_platform.infrastructure.data_queries import SqlQueryWork
from api_platform.infrastructure.data_routes import route_work
from api_platform.infrastructure.data_types import SqlDataTypeWork


async def test_list_filters_combine_and_order(env: Env) -> None:  # noqa: F811
    routes = RouteService(lambda: route_work(env.sessions))
    types = DataTypeService(lambda: SqlDataTypeWork(env.sessions), "d1")
    policy = decode_definition(LABEL_MODEL)
    jobs = await routes.create(env.admin, queue_spec(), "r")
    inbox = await routes.create(env.admin, route_spec("inbox2"), "r")
    job_type = await types.create(env.admin, "job_rows", "Jobs", policy, "r", 1, "jobs")
    box_type = await types.create(env.admin, "box_rows", "Box", policy, "r", 1, "inbox2")
    for created in (job_type, box_type):
        await types.status(env.admin, created.id, 1, "active", "r")
    worker = await env.user_actor(SCOPES)
    for name in ("Alpha one", "Beta", "alpha two"):
        await env.records.submit(worker, job_type.id, uuid4(), {"label": name}, "r")
    await env.records.submit(worker, box_type.id, uuid4(), {"label": "Alpha box"}, "r")
    queries = RecordQueryService(
        lambda: SqlQueryWork(env.sessions),
        AeadDataProtector(RING, JcsCanonicalizer()),
        decode_payload,
    )

    async def labels(**changes):
        items, total = await queries.page(env.admin, RecordFilter(page_size=50, **changes))
        return [i.projection["label"] for i in items], total

    assert (await labels(route_id=jobs.id))[1] == 3
    assert (await labels(route_id=inbox.id))[0] == ["Alpha box"]
    assert (await labels(type_id=job_type.id, search="alpha"))[0] == ["Alpha one", "alpha two"]
    assert (await labels(search="ALPHA"))[1] == 3  # across both routes, any case
    ordered, _ = await labels(type_id=job_type.id, descending=True)
    assert ordered == ["alpha two", "Beta", "Alpha one"]
    assert (await labels(type_id=job_type.id, where=(("label", "Beta"),)))[0] == ["Beta"]
    assert (await labels(search="alpha", where=(("label", "Beta"),)))[1] == 0  # filters combine

    # claimed rows leave the "unused" status; time ranges cut by creation time
    await env.claims.allocate(worker, job_type.id, uuid4(), "r", None)
    assert (await labels(type_id=job_type.id, status="used"))[1] == 1
    assert (await labels(type_id=job_type.id, status="unused"))[1] == 2
    now = datetime.now(UTC)
    async with env.sessions() as session, session.begin():
        await session.execute(
            sa.text("update data_records set created_at = :old where type_id = :t and seq = 1"),
            {"old": now - timedelta(days=10), "t": job_type.id.hex},
        )
    recent = await labels(type_id=job_type.id, created_from=now - timedelta(days=1))
    assert recent[1] == 2
    older = await labels(type_id=job_type.id, created_to=now - timedelta(days=1))
    assert older == (["Alpha one"], 1)
