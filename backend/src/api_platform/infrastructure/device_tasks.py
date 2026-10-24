"""PostgreSQL task adapter. Caller owns commit and approved identity/device lock order."""

from dataclasses import asdict, fields
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa

from api_platform.application.device_tasks import (
    TaskActor,
    TaskFact,
    TaskMachine,
    TaskPayload,
    TaskPull,
    TaskView,
)
from api_platform.application.identity_tokens import StoredToken, TokenSession, TokenUser
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import (
    api_tokens,
    auth_sessions,
    devices,
    security_audit_events,
    users,
)
from api_platform.infrastructure.identity_tokens import SqlTokenRepository
from api_platform.infrastructure.task_schema import (
    device_task_payloads,
    device_task_pull_requests,
    device_tasks,
)

FACT_COLUMNS = tuple(field.name for field in fields(TaskFact))


def view(row: sa.RowMapping) -> TaskView:
    return TaskView(
        TaskFact(**{key: row[key] for key in FACT_COLUMNS}),
        row["device_status"],
        row["current_epoch"],
        row["checked_at"],
    )


class SqlTaskRepository:
    def __init__(self, work: SqlAlchemyUnitOfWork) -> None:
        self._work = work

    async def identity(
        self, actor: TaskActor, device: UUID | None, *, lock: bool = True
    ) -> tuple[TokenUser | None, StoredToken | TokenSession | None, TokenUser | None]:
        session = self._work.session
        if lock:
            for key in sorted({actor.user_id} | ({device} if device else set())):
                await session.execute(
                    sa.select(users.c.id).where(users.c.id == key).with_for_update(read=True)
                )
        machine = isinstance(actor, TaskMachine)
        table = api_tokens if machine else auth_sessions
        key = actor.secret.id if isinstance(actor, TaskMachine) else actor.session_id
        if lock:
            await session.execute(
                sa.select(table.c.id).where(table.c.id == key).with_for_update(read=True)
            )
        repo = SqlTokenRepository(session)
        owner = await repo.user(actor.user_id)
        credential = await (repo.token(key) if machine else repo.session(key))
        subject = await repo.user(device) if device else None
        return owner, credential, subject

    async def device(self, device: UUID, *, write: bool) -> bool:
        result = await self._work.session.scalar(
            sa.select(devices.c.id).where(devices.c.id == device).with_for_update(read=not write)
        )
        return result is not None

    async def now(self) -> datetime:
        now = await self._work.session.scalar(
            sa.select(sa.func.clock_timestamp(type_=sa.DateTime(timezone=True)))
        )
        assert isinstance(now, datetime)
        return now

    def selection(self) -> sa.Select[Any]:
        return sa.select(
            *(device_tasks.c[key] for key in FACT_COLUMNS),
            users.c.status.label("device_status"),
            users.c.auth_epoch.label("current_epoch"),
            sa.func.statement_timestamp(type_=sa.DateTime(timezone=True)).label("checked_at"),
        ).select_from(device_tasks.join(users, users.c.id == device_tasks.c.device_id))

    async def task(self, key: UUID, *, lock: bool = False) -> TaskView | None:
        query = self.selection().where(device_tasks.c.id == key)
        if lock:
            query = query.with_for_update(of=device_tasks)
        row = (await self._work.session.execute(query)).mappings().one_or_none()
        return view(row) if row else None

    async def page(
        self, device: UUID, page: int, size: int, status: str | None
    ) -> tuple[list[TaskView], int]:
        query = self.selection().where(device_tasks.c.device_id == device)
        if status is not None:
            query = query.where(device_tasks.c.status == status)
        filtered = query.cte("filtered_tasks")
        total = sa.select(sa.func.count().label("total")).select_from(filtered).cte("task_total")
        selected = (
            sa.select(filtered)
            .order_by(filtered.c.created_at.desc(), filtered.c.id.desc())
            .offset((page - 1) * size)
            .limit(size)
            .cte("task_page")
        )
        rows = (
            (
                await self._work.session.execute(
                    sa.select(selected, total.c.total).select_from(
                        total.outerjoin(selected, sa.true())
                    )
                )
            )
            .mappings()
            .all()
        )
        return [view(row) for row in rows if row["id"] is not None], int(rows[0]["total"])

    async def candidate(self, device: UUID, *, inflight: bool) -> TaskView | None:
        query = self.selection().where(
            device_tasks.c.device_id == device,
            device_tasks.c.status.in_(["delivered", "running"] if inflight else ["queued"]),
        )
        row = (
            (
                await self._work.session.execute(
                    query.order_by(device_tasks.c.created_at, device_tasks.c.id)
                    .limit(1)
                    .with_for_update(of=device_tasks)
                )
            )
            .mappings()
            .one_or_none()
        )
        return view(row) if row else None

    async def save(self, fact: TaskFact, *, create: bool = False) -> None:
        query: sa.Insert | sa.Update
        values = asdict(fact)
        values.update(
            input_kind="input",
            result_kind="result" if fact.report_id else None,
            reconciliation_kind="reconciliation" if fact.status == "reconciled" else None,
        )
        if create:
            query = device_tasks.insert().values(**values)
        else:
            query = device_tasks.update().where(device_tasks.c.id == fact.id).values(**values)
        await self._work.session.execute(query)

    async def payload(self, key: UUID, kind: str) -> TaskPayload | None:
        row = (
            (
                await self._work.session.execute(
                    sa.select(device_task_payloads).where(
                        device_task_payloads.c.task_id == key, device_task_payloads.c.kind == kind
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return (
            TaskPayload(row["key_id"], row["nonce"], row["ciphertext"], row["created_at"])
            if row
            else None
        )

    async def add_payload(self, key: UUID, kind: str, payload: TaskPayload) -> None:
        await self._work.session.execute(
            device_task_payloads.insert().values(
                task_id=key, kind=kind, key_purpose="task_encryption", **asdict(payload)
            )
        )

    async def pull(self, device: UUID, key: UUID) -> TaskPull | None:
        row = (
            (
                await self._work.session.execute(
                    sa.select(device_task_pull_requests).where(
                        device_task_pull_requests.c.device_id == device,
                        device_task_pull_requests.c.pull_id == key,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return (
            TaskPull(**{key: value for key, value in row.items() if key != "device_id"})
            if row
            else None
        )

    async def add_pull(self, device: UUID, pull: TaskPull) -> None:
        await self._work.session.execute(
            device_task_pull_requests.insert().values(device_id=device, **asdict(pull))
        )

    async def audit(
        self, actor: TaskActor, target: UUID, action: str, now: datetime, request_id: str
    ) -> None:
        await self._work.session.execute(
            security_audit_events.insert().values(
                id=uuid4(),
                actor_id=actor.user_id,
                actor_type="machine" if isinstance(actor, TaskMachine) else "human",
                target_id=target,
                action=action,
                occurred_at=now,
                outcome="success",
                request_id=request_id,
                details={},
            )
        )


class SqlTaskWork(SqlAlchemyUnitOfWork):
    @property
    def tasks(self) -> SqlTaskRepository:
        return SqlTaskRepository(self)
