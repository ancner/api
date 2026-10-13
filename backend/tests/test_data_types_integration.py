"""PostgreSQL transaction, definition-freeze, conflict and audit verification."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
import sqlalchemy as sa
from test_data_foundation import keys
from test_session_integration import session_case as session_case

from api_platform.application.data_types import DataActor, DataPolicyChanged, DataTypeService
from api_platform.application.identity_tokens import IdentityForbidden
from api_platform.domain.data_rules import DataPolicy
from api_platform.infrastructure.data_keys import register_bindings
from api_platform.infrastructure.data_schema import data_types
from api_platform.infrastructure.data_types import SqlDataTypeRepository, SqlDataTypeWork
from api_platform.infrastructure.identity_schema import (
    auth_sessions,
    roles,
    security_audit_events,
    users,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def type_case(session_case):
    case = session_case
    async with case["factory"]() as session, session.begin():
        await register_bindings(session, keys())
        await session.execute(
            auth_sessions.update()
            .where(auth_sessions.c.id == case["session"])
            .values(reauthenticated_at=datetime.now(UTC))
        )
    service = DataTypeService(lambda: SqlDataTypeWork(case["factory"]), "d1")
    actor = DataActor(
        case["user"], case["session"], access_expires_at=datetime.now(UTC) + timedelta(minutes=10)
    )
    return service, actor, case


async def test_type_lifecycle_freeze_pagination_and_exact_audit(type_case, identity_engine):
    service, actor, _ = type_case
    draft = await service.create(
        actor, "accounts", "Accounts", DataPolicy("content", "owner"), "request"
    )
    changed = await service.edit(
        actor, draft.id, 1, DataPolicy("fields", "owner", ("/account",)), "request"
    )
    active = await service.status(actor, draft.id, 2, "active", "request")
    assert active.revision == 3 and active.frozen_at and active.dedup_key_id == "d1"
    with pytest.raises(DataPolicyChanged):
        await service.edit(actor, draft.id, 3, DataPolicy("content", "type"), "request")
    paused = await service.status(actor, draft.id, 3, "paused", "request")
    restored = await service.status(actor, draft.id, 4, "active", "request")
    assert restored.policy == changed.policy and restored.frozen_at == active.frozen_at
    assert paused.revision == 4 and restored.revision == 5
    assert await service.get(actor, draft.id) == restored
    assert await service.page(actor, 1, 20) == ([restored], 1)
    assert await service.page(actor, 2, 20) == ([], 1)
    async with identity_engine.connect() as connection:
        events = (
            (
                await connection.execute(
                    sa.select(security_audit_events)
                    .where(security_audit_events.c.action.like("data.%"))
                    .order_by(security_audit_events.c.occurred_at)
                )
            )
            .mappings()
            .all()
        )
        assert [e["action"] for e in events] == [
            "data.type.create",
            "data.type.update",
            "data.type.activate",
            "data.type.pause",
            "data.type.activate",
        ]
        assert [e["details"]["revision"] for e in events] == [1, 2, 3, 4, 5]
        assert all(set(e["details"]) == {"revision", "status"} for e in events)


async def test_two_concurrent_definition_updates_have_one_winner(type_case, identity_engine):
    service, actor, _ = type_case
    draft = await service.create(
        actor, "accounts", "Accounts", DataPolicy("content", "owner"), "request"
    )
    results = await asyncio.gather(
        *(
            service.edit(actor, draft.id, 1, DataPolicy("content", scope), "request")
            for scope in ("owner", "type")
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(result, DataPolicyChanged) for result in results) == 1
    assert (await service.get(actor, draft.id)).revision == 2
    async with identity_engine.connect() as connection:
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "data.type.update")
            )
            == 1
        )


async def test_duplicate_code_and_audit_failure_do_not_commit(type_case, identity_engine):
    service, actor, _ = type_case
    await service.create(actor, "accounts", "Accounts", DataPolicy("content", "owner"), "request")
    with pytest.raises(DataPolicyChanged):
        await service.create(actor, "accounts", "Other", DataPolicy("content", "type"), "request")
    with patch.object(
        SqlDataTypeRepository,
        "audit",
        AsyncMock(side_effect=RuntimeError("synthetic audit failure")),
    ):
        with pytest.raises(RuntimeError):
            await service.create(
                actor, "resources", "Resources", DataPolicy("content", "owner"), "request"
            )
    async with identity_engine.connect() as connection:
        assert await connection.scalar(sa.select(sa.func.count()).select_from(data_types)) == 1
        assert (
            await connection.scalar(
                sa.select(sa.func.count())
                .select_from(security_audit_events)
                .where(security_audit_events.c.action == "data.type.create")
            )
            == 1
        )


async def test_role_reduction_after_preflight_denies_write(type_case, identity_engine):
    service, actor, _ = type_case
    await service.preflight(actor)
    async with identity_engine.begin() as connection:
        role = await connection.scalar(sa.select(roles.c.id).where(roles.c.code == "admin"))
        await connection.execute(
            users.update().where(users.c.id == actor.user_id).values(role_id=role)
        )
    with pytest.raises(IdentityForbidden):
        await service.create(
            actor, "accounts", "Accounts", DataPolicy("content", "owner"), "request"
        )
    assert await service.page(actor, 1, 20) == ([], 0)
