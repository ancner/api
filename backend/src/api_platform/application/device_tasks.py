"""ADR-027 task control. Platform facts never authorize repeating external side effects."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    IdentityReauthenticationRequired,
    StoredToken,
    TokenSecret,
    TokenSecurity,
    TokenSession,
    TokenUser,
    _actor,
)
from api_platform.application.reauthentication_policy import reauthentication_required
from api_platform.application.task_crypto import TaskCiphertext, TaskPayloadContext, TaskProtector
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.data_rules import Canonicalizer, Json
from api_platform.domain.task_rules import (
    MAX_TASK_REVISION,
    TASK_STATES,
    TaskObservation,
    TaskUnavailableError,
    TaskValidationError,
    encode_task_payload,
    observe_task,
    validate_task_labels,
)


class TaskConflict(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class TaskNotFound(ValueError):
    pass


class _ReportSnapshotChanged(Exception):
    """Concurrent identical report: verify immutable evidence in a fresh read-only phase."""


@dataclass(frozen=True, repr=False)
class TaskMachine:
    user_id: UUID
    secret: TokenSecret


TaskActor = ActorReference | TaskMachine


@dataclass(frozen=True)
class TaskHuman(ActorReference):
    access_expires_at: datetime


@dataclass(frozen=True)
class TaskFact:
    id: UUID
    device_id: UUID
    created_by: UUID
    task_type: str
    task_version: int
    timeout_seconds: int
    created_at: datetime
    updated_at: datetime
    revision: int = 1
    status: str = "queued"
    review_required: bool = False
    delivery_id: UUID | None = None
    delivered_at: datetime | None = None
    delivery_epoch: int | None = None
    instance_id: UUID | None = None
    started_at: datetime | None = None
    report_id: UUID | None = None
    report_outcome: str | None = None
    reported_at: datetime | None = None
    terminal_at: datetime | None = None
    reconciled_by: UUID | None = None
    resolution: str | None = None


@dataclass(frozen=True)
class TaskView:
    fact: TaskFact
    device_status: str
    current_epoch: int
    checked_at: datetime

    def observation(self) -> TaskObservation:
        return observe_task(
            status=self.fact.status,
            timeout_seconds=self.fact.timeout_seconds,
            updated_at=self.fact.updated_at,
            delivered_at=self.fact.delivered_at,
            delivery_epoch=self.fact.delivery_epoch,
            current_epoch=self.current_epoch,
            device_status=self.device_status,
            review_required=self.fact.review_required,
            checked_at=self.checked_at,
        )


@dataclass(frozen=True, repr=False)
class TaskPayload:
    key_id: str
    nonce: bytes
    ciphertext: bytes
    created_at: datetime


@dataclass(frozen=True)
class TaskPull:
    pull_id: UUID
    outcome: str
    task_id: UUID | None
    delivery_id: UUID | None
    created_at: datetime


class TaskRepository(Protocol):
    async def identity(
        self, actor: TaskActor, device: UUID | None, *, lock: bool = True
    ) -> tuple[TokenUser | None, StoredToken | TokenSession | None, TokenUser | None]: ...
    async def device(self, device: UUID, *, write: bool) -> bool: ...
    async def now(self) -> datetime: ...
    async def task(self, key: UUID, *, lock: bool = False) -> TaskView | None: ...
    async def page(
        self, device: UUID, page: int, size: int, status: str | None
    ) -> tuple[list[TaskView], int]: ...
    async def candidate(self, device: UUID, *, inflight: bool) -> TaskView | None: ...
    async def save(self, fact: TaskFact, *, create: bool = False) -> None: ...
    async def payload(self, key: UUID, kind: str) -> TaskPayload | None: ...
    async def add_payload(self, key: UUID, kind: str, payload: TaskPayload) -> None: ...
    async def pull(self, device: UUID, key: UUID) -> TaskPull | None: ...
    async def add_pull(self, device: UUID, pull: TaskPull) -> None: ...
    async def audit(
        self, actor: TaskActor, target: UUID, action: str, now: datetime, request_id: str
    ) -> None: ...


class TaskWork(UnitOfWork, Protocol):
    @property
    def tasks(self) -> TaskRepository: ...


def identifier(value: UUID) -> None:
    if not isinstance(value, UUID) or value.version != 4:
        raise TaskValidationError()


def revision(value: int) -> None:
    if type(value) is not int or not 1 <= value <= MAX_TASK_REVISION:
        raise TaskValidationError()


def advance(fact: TaskFact, now: datetime, expected: int | None = None) -> TaskFact:
    if now < fact.updated_at:
        raise TaskUnavailableError()
    if expected is not None and expected != fact.revision:
        raise TaskConflict("TASK_REVISION_CONFLICT")
    if fact.revision == MAX_TASK_REVISION:
        raise TaskConflict("TASK_REVISION_EXHAUSTED")
    return replace(fact, revision=fact.revision + 1, updated_at=now)


def context(fact: TaskFact, kind: str, key_id: str) -> TaskPayloadContext:
    return TaskPayloadContext(
        fact.id,
        fact.device_id,
        fact.task_type,
        fact.task_version,
        kind,
        None if kind == "input" else fact.instance_id,
        fact.report_id if kind == "result" else None,
        key_id,
    )


class TaskService:
    def __init__(
        self,
        factory: Callable[[], TaskWork],
        security: TokenSecurity,
        protector: TaskProtector,
        canonicalizer: Canonicalizer,
    ) -> None:
        self.factory, self.security = factory, security
        self.protector, self.canonicalizer = protector, canonicalizer

    async def authorize(
        self,
        work: TaskWork,
        actor: TaskActor,
        device: UUID | None = None,
        *,
        action: str = "task.read",
        write: bool = False,
        raw: bool = False,
        held: bool = False,
    ) -> tuple[TokenUser | None, datetime]:
        owner, credential, subject = await work.tasks.identity(actor, device, lock=not held)
        found = (
            await work.tasks.device(device, write=write)
            if device is not None and not held
            else True
        )
        now = await work.tasks.now()
        if isinstance(actor, TaskMachine):
            if (
                owner is None
                or not isinstance(credential, StoredToken)
                or credential.metadata.user_id != actor.user_id
                or not self.security.matches(actor.secret, credential.digest)
                or owner.state.status != "active"
                or credential.metadata.revoked_at is not None
                or not credential.metadata.created_at <= now < credential.metadata.expires_at
            ):
                raise AuthenticationFailed()
            scopes = credential.metadata.scopes & owner.permissions & owner.machine_permissions
            if (
                not owner.device_managed
                or owner.role != "api_user"
                or owner.state.principal_type != "machine"
                or not {"task.read", action} <= scopes
                or action not in {"task.read", "task.pull", "task.execute", "task.payload.read"}
            ):
                raise IdentityForbidden()
            if device is not None and device != actor.user_id:
                raise TaskNotFound()
        else:
            if isinstance(actor, TaskHuman) and now >= actor.access_expires_at:
                raise AuthenticationFailed()
            owner = _actor(
                owner,
                credential if isinstance(credential, TokenSession) else None,
                "task.read",
                now,
            )
            required = {"device.read", action} | ({"device.manage"} if write else set())
            if (
                owner.role != "super_admin"
                or owner.state.principal_type != "human"
                or not required <= owner.permissions
            ):
                raise IdentityForbidden()
            if (write or raw) and reauthentication_required():
                assert isinstance(credential, TokenSession)
                if (
                    credential.reauthenticated_at is None
                    or not now - timedelta(minutes=5) <= credential.reauthenticated_at <= now
                ):
                    raise IdentityReauthenticationRequired()
        if device is not None:
            if subject is None or not subject.device_managed or not found:
                raise TaskNotFound()
            if subject.role != "api_user" or subject.state.principal_type != "machine":
                raise TaskUnavailableError()
            now = await work.tasks.now()
        return subject, now

    async def preflight(self, actor: TaskActor) -> None:
        async with self.factory() as work:
            await self.authorize(work, actor)

    async def locked(
        self,
        work: TaskWork,
        actor: TaskActor,
        key: UUID,
        *,
        action: str = "task.read",
        write: bool = False,
        raw: bool = False,
    ) -> tuple[TaskView, datetime]:
        identifier(key)
        peek = await work.tasks.task(key)
        if peek is None:
            await self.authorize(work, actor, action=action, write=write, raw=raw)
            raise TaskNotFound()
        _, now = await self.authorize(
            work, actor, peek.fact.device_id, action=action, write=write, raw=raw
        )
        current = await work.tasks.task(key, lock=write)
        if current is None or current.fact.device_id != peek.fact.device_id:
            raise TaskNotFound()
        if write:
            _, now = await self.authorize(
                work, actor, current.fact.device_id, action=action, write=True, raw=raw, held=True
            )
            current = replace(current, checked_at=now)
        return current, now

    async def get(self, actor: TaskActor, key: UUID) -> TaskView:
        async with self.factory() as work:
            value, _ = await self.locked(work, actor, key)
            return value

    async def page(
        self, actor: TaskActor, device: UUID | None, page: int, size: int, status: str | None
    ) -> tuple[list[TaskView], int]:
        if (
            type(page) is not int
            or not 1 <= page <= 999999999
            or type(size) is not int
            or not 1 <= size <= 100
            or status not in TASK_STATES | {None}
        ):
            raise TaskValidationError()
        if isinstance(actor, TaskMachine):
            if device is not None:
                raise TaskValidationError()
            device = actor.user_id
        if device is None:
            raise TaskValidationError()
        identifier(device)
        async with self.factory() as work:
            await self.authorize(work, actor, device)
            return await work.tasks.page(device, page, size, status)

    def encrypt(
        self, fact: TaskFact, kind: str, value: dict[str, Json], now: datetime
    ) -> TaskPayload:
        encode_task_payload(self.canonicalizer, value, kind)
        key_id = self.protector.active_key_id
        encrypted = self.protector.encrypt(value, context(fact, kind, key_id))
        return TaskPayload(key_id, encrypted.nonce, encrypted.ciphertext, now)

    def decrypt(self, fact: TaskFact, kind: str, value: TaskPayload) -> dict[str, Json]:
        return self.protector.decrypt(
            TaskCiphertext(value.nonce, value.ciphertext), context(fact, kind, value.key_id)
        )

    async def create(
        self,
        actor: TaskActor,
        key: UUID,
        device: UUID,
        task_type: str,
        version: int,
        timeout_seconds: int,
        value: dict[str, Json],
        request_id: str,
    ) -> TaskView:
        identifier(key)
        identifier(device)
        validate_task_labels(task_type, version, timeout_seconds)
        if not isinstance(actor, ActorReference):
            raise IdentityForbidden()
        async with self.factory() as work:
            _, now = await self.authorize(work, actor, device, action="task.manage", write=True)
        prepared = TaskFact(
            key, device, actor.user_id, task_type, version, timeout_seconds, now, now
        )
        encrypted = self.encrypt(prepared, "input", value, now)
        async with self.factory() as work:
            subject, now = await self.authorize(
                work, actor, device, action="task.manage", write=True
            )
            if subject is None or subject.state.status != "active":
                raise TaskConflict("TASK_STATE_CONFLICT")
            if await work.tasks.task(key) is not None:
                raise TaskConflict("TASK_ID_CONFLICT")
            fact = replace(prepared, created_at=now, updated_at=now)
            await work.tasks.save(fact, create=True)
            await work.tasks.add_payload(key, "input", replace(encrypted, created_at=now))
            await work.tasks.audit(actor, key, "task.create", now, request_id)
            result = await work.tasks.task(key)
            assert result is not None
            await work.commit()
            return result

    async def pull(
        self, actor: TaskActor, key: UUID, request_id: str, *, read: bool = False
    ) -> tuple[TaskPull, bool]:
        identifier(key)
        if not isinstance(actor, TaskMachine):
            raise IdentityForbidden()
        async with self.factory() as work:
            subject, now = await self.authorize(
                work, actor, actor.user_id, action="task.pull", write=not read
            )
            old = await work.tasks.pull(actor.user_id, key)
            if old is not None:
                return old, False
            if read:
                raise TaskNotFound()
            current = await work.tasks.candidate(actor.user_id, inflight=True)
            subject, now = await self.authorize(
                work, actor, actor.user_id, action="task.pull", write=True, held=True
            )
            if current is not None:
                if now < current.fact.updated_at:
                    raise TaskUnavailableError()
                current = replace(current, checked_at=now)
            outcome = "no_task"
            if current is not None:
                outcome = (
                    "review_required"
                    if current.observation().requires_manual_review
                    else "existing"
                )
            else:
                current = await work.tasks.candidate(actor.user_id, inflight=False)
                if current is not None:
                    subject, now = await self.authorize(
                        work, actor, actor.user_id, action="task.pull", write=True, held=True
                    )
                    assert subject is not None
                    fact = replace(
                        advance(current.fact, now),
                        status="delivered",
                        delivery_id=uuid4(),
                        delivered_at=now,
                        delivery_epoch=subject.state.auth_epoch,
                    )
                    await work.tasks.save(fact)
                    await work.tasks.audit(actor, fact.id, "task.deliver", now, request_id)
                    current = replace(current, fact=fact)
                    outcome = "delivered"
            result = TaskPull(
                key,
                outcome,
                current.fact.id if current else None,
                current.fact.delivery_id if current else None,
                now,
            )
            await work.tasks.add_pull(actor.user_id, result)
            await work.commit()
            return result, True

    async def start(
        self,
        actor: TaskActor,
        key: UUID,
        delivery: UUID,
        instance: UUID,
        expected: int,
        request_id: str,
    ) -> TaskView:
        identifier(delivery)
        identifier(instance)
        revision(expected)
        if not isinstance(actor, TaskMachine):
            raise IdentityForbidden()
        async with self.factory() as work:
            current, now = await self.locked(work, actor, key, action="task.execute", write=True)
            fact = current.fact
            if fact.delivery_id != delivery:
                raise TaskConflict("TASK_INSTANCE_CONFLICT")
            if fact.status == "running" and fact.instance_id == instance:
                return current
            if fact.instance_id is not None:
                raise TaskConflict("TASK_INSTANCE_CONFLICT")
            if fact.status != "delivered" or current.observation().requires_manual_review:
                raise TaskConflict("TASK_STATE_CONFLICT")
            fact = replace(
                advance(fact, now, expected), status="running", instance_id=instance, started_at=now
            )
            await work.tasks.save(fact)
            await work.tasks.audit(actor, key, "task.start", now, request_id)
            result = await work.tasks.task(key)
            assert result is not None
            await work.commit()
            return result

    async def payload_snapshot(
        self, actor: TaskActor, key: UUID, kind: str, *, report: bool = False
    ) -> tuple[TaskView, TaskPayload | None]:
        if kind not in {"input", "result", "reconciliation"}:
            raise TaskValidationError()
        if kind == "reconciliation" and isinstance(actor, TaskMachine):
            raise IdentityForbidden()
        async with self.factory() as work:
            current, _ = await self.locked(
                work,
                actor,
                key,
                action="task.execute" if report else "task.payload.read",
                raw=not report,
            )
            if (
                not report
                and kind == "input"
                and isinstance(actor, TaskMachine)
                and current.fact.delivery_id is None
            ):
                raise TaskNotFound()
            payload = await work.tasks.payload(key, kind)
            if payload is None and not report:
                raise TaskNotFound()
            return current, payload

    async def payload(
        self, actor: TaskActor, key: UUID, kind: str, request_id: str
    ) -> dict[str, Json]:
        snapshot, encrypted = await self.payload_snapshot(actor, key, kind)
        assert encrypted is not None
        plaintext = self.decrypt(snapshot.fact, kind, encrypted)
        async with self.factory() as work:
            current, now = await self.locked(work, actor, key, action="task.payload.read", raw=True)
            if current.fact != snapshot.fact or await work.tasks.payload(key, kind) != encrypted:
                raise TaskUnavailableError()
            await work.tasks.audit(actor, key, "task.payload.read", now, request_id)
            await work.commit()
            return plaintext

    async def report(
        self,
        actor: TaskActor,
        key: UUID,
        delivery: UUID,
        instance: UUID | None,
        report: UUID,
        outcome: str,
        expected: int,
        value: dict[str, Json],
        request_id: str,
    ) -> TaskView:
        try:
            return await self._report(
                actor, key, delivery, instance, report, outcome, expected, value, request_id
            )
        except _ReportSnapshotChanged:
            # No write retry: the concurrent committed evidence is only decrypted and rechecked.
            snapshot, payload = await self.payload_snapshot(actor, key, "result", report=True)
            if (
                payload is None
                or snapshot.fact.delivery_id != delivery
                or snapshot.fact.instance_id != instance
                or snapshot.fact.report_id != report
                or snapshot.fact.report_outcome != outcome
                or encode_task_payload(
                    self.canonicalizer, self.decrypt(snapshot.fact, "result", payload), "result"
                )
                != encode_task_payload(self.canonicalizer, value, "result")
            ):
                raise TaskConflict("TASK_REPORT_CONFLICT") from None
            async with self.factory() as work:
                current, _ = await self.locked(work, actor, key, action="task.execute")
                if (
                    current.fact != snapshot.fact
                    or await work.tasks.payload(key, "result") != payload
                ):
                    raise TaskConflict("TASK_REPORT_CONFLICT") from None
                return current

    async def _report(
        self,
        actor: TaskActor,
        key: UUID,
        delivery: UUID,
        instance: UUID | None,
        report: UUID,
        outcome: str,
        expected: int,
        value: dict[str, Json],
        request_id: str,
    ) -> TaskView:
        for item in (delivery, report):
            identifier(item)
        if instance is not None:
            identifier(instance)
        revision(expected)
        if outcome not in {"succeeded", "failed", "rejected"} or (
            (outcome == "rejected") != (instance is None)
        ):
            raise TaskValidationError()
        if not isinstance(actor, TaskMachine):
            raise IdentityForbidden()
        encoded = encode_task_payload(self.canonicalizer, value, "result")
        snapshot, old = await self.payload_snapshot(actor, key, "result", report=True)
        exact = (
            snapshot.fact.delivery_id == delivery
            and snapshot.fact.instance_id == instance
            and snapshot.fact.report_id == report
            and snapshot.fact.report_outcome == outcome
        )
        if old is not None:
            exact = (
                exact
                and encode_task_payload(
                    self.canonicalizer, self.decrypt(snapshot.fact, "result", old), "result"
                )
                == encoded
            )
            prepared = None
        else:
            prepared = self.encrypt(
                replace(snapshot.fact, report_id=report, instance_id=instance),
                "result",
                value,
                snapshot.checked_at,
            )
        async with self.factory() as work:
            current, now = await self.locked(work, actor, key, action="task.execute", write=True)
            fact = current.fact
            if fact != snapshot.fact or await work.tasks.payload(key, "result") != old:
                if (
                    fact.report_id == report
                    and fact.report_outcome == outcome
                    and fact.delivery_id == delivery
                    and fact.instance_id == instance
                ):
                    raise _ReportSnapshotChanged()
                raise TaskConflict("TASK_REPORT_CONFLICT")
            if old is not None:
                if not exact:
                    raise TaskConflict("TASK_REPORT_CONFLICT")
                return current
            if fact.report_id is not None or fact.status not in {"delivered", "running"}:
                raise TaskConflict("TASK_STATE_CONFLICT")
            if fact.delivery_id != delivery or fact.instance_id != instance:
                raise TaskConflict("TASK_REPORT_CONFLICT")
            unknown = current.observation().requires_manual_review
            if outcome == "rejected" and (fact.status != "delivered" or unknown):
                raise TaskConflict("TASK_STATE_CONFLICT")
            if outcome != "rejected" and fact.status != "running":
                raise TaskConflict("TASK_STATE_CONFLICT")
            assert prepared is not None
            fact = replace(
                advance(fact, now, expected),
                report_id=report,
                report_outcome=outcome,
                reported_at=now,
                status=fact.status if unknown else ("failed" if outcome == "rejected" else outcome),
                review_required=unknown,
                terminal_at=None if unknown else now,
            )
            await work.tasks.add_payload(key, "result", replace(prepared, created_at=now))
            await work.tasks.save(fact)
            await work.tasks.audit(actor, key, "task.report", now, request_id)
            result = await work.tasks.task(key)
            assert result is not None
            await work.commit()
            return result

    async def close(
        self,
        actor: TaskActor,
        key: UUID,
        expected: int,
        request_id: str,
        *,
        resolution: str | None = None,
        stopped: bool = False,
        evidence: dict[str, Json] | None = None,
    ) -> TaskView:
        revision(expected)
        if not isinstance(actor, ActorReference):
            raise IdentityForbidden()
        prepared = None
        snapshot = None
        if resolution is not None:
            if (
                resolution not in {"confirmed_success", "confirmed_failure", "stopped_unknown"}
                or stopped is not True
                or evidence is None
            ):
                raise TaskValidationError()
            async with self.factory() as work:
                snapshot, _ = await self.locked(
                    work, actor, key, action="task.reconcile", write=True
                )
            prepared = self.encrypt(snapshot.fact, "reconciliation", evidence, snapshot.checked_at)
        async with self.factory() as work:
            current, now = await self.locked(
                work,
                actor,
                key,
                action="task.reconcile" if resolution else "task.manage",
                write=True,
            )
            if snapshot is not None and current.fact != snapshot.fact:
                raise TaskConflict("TASK_REVISION_CONFLICT")
            if current.fact.status not in ({"delivered", "running"} if resolution else {"queued"}):
                raise TaskConflict("TASK_STATE_CONFLICT")
            fact = replace(
                advance(current.fact, now, expected),
                status="reconciled" if resolution else "cancelled",
                terminal_at=now,
                reconciled_by=actor.user_id if resolution else None,
                resolution=resolution,
            )
            if prepared is not None:
                await work.tasks.add_payload(
                    key, "reconciliation", replace(prepared, created_at=now)
                )
            await work.tasks.save(fact)
            await work.tasks.audit(
                actor, key, "task.reconcile" if resolution else "task.cancel", now, request_id
            )
            result = await work.tasks.task(key)
            assert result is not None
            await work.commit()
            return result
