"""Status-based allocation, request recovery and result reporting; no storage dependencies."""

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID, uuid4

from api_platform.application.data_crypto import DataProtector, DataUnavailableError
from api_platform.application.data_queries import PayloadDecoder
from api_platform.application.data_records import RecordCandidate
from api_platform.application.data_states import (
    ORDERS,
    AccessContext,
    Order,
    Status,
    StatusChange,
    check_access,
    ensure_open,
)
from api_platform.application.data_types import DataActor, DataIdentityRepository, authorize
from api_platform.application.identity_tokens import IdentityNotFound
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.data_rules import DataValidationError, Json


class ClaimTransactionAborted(RuntimeError):
    """Only known PostgreSQL 40P01/40001 after transaction cleanup."""


class ClaimRequestRace(RuntimeError):
    """Only the named subject/request unique constraint, after full rollback."""


class ClaimRequestConflict(ValueError):
    pass


@dataclass(frozen=True)
class ClaimResult:
    id: UUID
    request_id: UUID
    type_id: UUID
    outcome: Literal["allocated", "no_candidate"]
    record_id: UUID | None
    created_at: datetime
    subject_id: UUID = field(repr=False)


@dataclass(frozen=True)
class ClaimFilter:
    page: int = 1
    page_size: int = 20
    request_id: UUID | None = None
    type_id: UUID | None = None

    def validate(self) -> None:
        if (
            type(self.page) is not int
            or not 1 <= self.page <= 999999999
            or type(self.page_size) is not int
            or not 1 <= self.page_size <= 100
        ):
            raise DataValidationError()
        for value in (self.request_id, self.type_id):
            if value is not None and (not isinstance(value, UUID) or value.version != 4):
                raise DataValidationError()


class ClaimRepository(DataIdentityRepository, Protocol):
    async def request(self, subject: UUID, request_id: UUID) -> ClaimResult | None: ...
    async def get(self, subject: UUID, identifier: UUID) -> ClaimResult | None: ...
    async def page(self, subject: UUID, filters: ClaimFilter) -> tuple[list[ClaimResult], int]: ...
    async def type_exists(self, type_id: UUID) -> bool: ...
    async def access(self, actor: DataActor, type_id: UUID) -> AccessContext: ...
    async def take(
        self, type_id: UUID, order: Order, repeat: bool, now: datetime
    ) -> UUID | None: ...
    async def set_status(
        self,
        record_id: UUID,
        target: Status,
        allowed_from: frozenset[Status] | None,
        actor_id: UUID,
        now: datetime,
        subject: UUID | None,
    ) -> StatusChange | None: ...
    async def create(self, value: ClaimResult) -> None: ...
    async def source(self, record_id: UUID) -> RecordCandidate | None: ...
    async def audit(
        self, actor: DataActor, value: ClaimResult, action: str, request_id: str, principal: str
    ) -> None: ...


class ClaimWork(UnitOfWork, Protocol):
    @property
    def claims(self) -> ClaimRepository: ...


ClaimFactory = Callable[[], AbstractAsyncContextManager[ClaimWork]]


def replay(value: ClaimResult, type_id: UUID) -> tuple[ClaimResult, bool]:
    if value.type_id != type_id:
        raise ClaimRequestConflict()
    return value, False


class ClaimService:
    def __init__(
        self, factory: ClaimFactory, protector: DataProtector, decoder: PayloadDecoder
    ) -> None:
        self._factory, self._protector, self._decoder = factory, protector, decoder

    async def preflight(self, actor: DataActor) -> None:
        async with self._factory() as work:
            await authorize(work.claims, actor, action="data.claim")

    async def allocate(
        self,
        actor: DataActor,
        type_id: UUID,
        request_id: UUID,
        correlation_id: str,
        order: Order | None = None,
    ) -> tuple[ClaimResult, bool]:
        if any(
            not isinstance(value, UUID) or value.version != 4 for value in (type_id, request_id)
        ) or (order is not None and order not in ORDERS):
            raise DataValidationError()
        try:
            # Includes acquisition, backoff, commit and same-key race reconciliation.
            # Context-manager cleanup completes before timeout/aborted errors escape.
            async with asyncio.timeout(5):
                for attempt in range(3):
                    try:
                        return await self._attempt(
                            actor, type_id, request_id, correlation_id, order
                        )
                    except ClaimRequestRace:
                        # Never select another candidate after this named collision.
                        async with self._factory() as work:
                            await authorize(work.claims, actor, action="data.claim")
                            value = await work.claims.request(actor.user_id, request_id)
                            if value is None:
                                raise DataUnavailableError() from None
                            return replay(value, type_id)
                    except ClaimTransactionAborted:
                        if attempt == 2:
                            raise DataUnavailableError() from None
                        await asyncio.sleep(0.025 * (attempt + 1))
        except TimeoutError:
            raise DataUnavailableError() from None
        raise DataUnavailableError()

    async def _attempt(
        self,
        actor: DataActor,
        type_id: UUID,
        request_id: UUID,
        correlation_id: str,
        order: Order | None,
    ) -> tuple[ClaimResult, bool]:
        async with self._factory() as work:
            repo = work.claims
            await authorize(repo, actor, action="data.claim")
            old = await repo.request(actor.user_id, request_id)
            if old is not None:
                return replay(old, type_id)
            if not await repo.type_exists(type_id):
                raise IdentityNotFound()
            context = await repo.access(actor, type_id)
            ensure_open(context.settings, "claim")
            check_access(context, actor, type_id, "claim")
            now = datetime.now(UTC)
            record_id = await repo.take(
                type_id,
                order or context.settings.default_order,
                context.settings.allow_repeat_claim,
                now,
            )
            value = ClaimResult(
                uuid4(),
                request_id,
                type_id,
                "allocated" if record_id is not None else "no_candidate",
                record_id,
                now,
                actor.user_id,
            )
            await repo.create(value)
            user = await authorize(repo, actor, action="data.claim")
            await repo.audit(
                actor, value, "data.claim.allocate", correlation_id, user.state.principal_type
            )
            await work.commit()
            return value, True

    async def page(self, actor: DataActor, filters: ClaimFilter) -> tuple[list[ClaimResult], int]:
        filters.validate()
        async with self._factory() as work:
            await authorize(work.claims, actor, action="data.claim.read")
            result = await work.claims.page(actor.user_id, filters)
            await authorize(work.claims, actor, action="data.claim.read")
            return result

    async def get(self, actor: DataActor, identifier: UUID) -> ClaimResult:
        async with self._factory() as work:
            await authorize(work.claims, actor, action="data.claim.read")
            result = await work.claims.get(actor.user_id, identifier)
            if result is None:
                raise IdentityNotFound()
            await authorize(work.claims, actor, action="data.claim.read")
            return result

    async def payload(self, actor: DataActor, identifier: UUID, request_id: str) -> dict[str, Json]:
        async with self._factory() as work:
            await authorize(work.claims, actor, action="data.claim.payload.read")
            claim = await work.claims.get(actor.user_id, identifier)
            if claim is None or claim.outcome != "allocated" or claim.record_id is None:
                raise IdentityNotFound()
            snapshot = await work.claims.source(claim.record_id)
            if snapshot is None or snapshot.metadata.type_id != claim.type_id:
                raise DataUnavailableError()
        plaintext = self._protector.decrypt(snapshot.encrypted, snapshot.context)
        try:
            decoded = self._decoder(plaintext)
        except DataValidationError:
            raise DataUnavailableError() from None
        async with self._factory() as work:
            await authorize(work.claims, actor, action="data.claim.payload.read")
            if (
                await work.claims.get(actor.user_id, identifier) != claim
                or await work.claims.source(claim.record_id) != snapshot
            ):
                raise DataUnavailableError()
            user = await authorize(work.claims, actor, action="data.claim.payload.read")
            await work.claims.audit(
                actor, claim, "data.claim.payload.read", request_id, user.state.principal_type
            )
            await work.commit()
        return decoded

    async def report(
        self,
        actor: DataActor,
        claim_id: UUID,
        result: Literal["succeeded", "released"],
        correlation_id: str,
    ) -> StatusChange:
        """The claimant reports the outcome of using the record: succeeded, or give it back."""
        if result not in {"succeeded", "released"}:
            raise DataValidationError()
        target: Status = "succeeded" if result == "succeeded" else "unused"
        allowed: frozenset[Status] = (
            frozenset({"used", "unused", "succeeded"})
            if result == "succeeded"
            else frozenset({"used", "unused"})
        )
        async with self._factory() as work:
            repo = work.claims
            user = await authorize(repo, actor, action="data.claim")
            claim = await repo.get(actor.user_id, claim_id)
            if claim is None or claim.outcome != "allocated" or claim.record_id is None:
                raise IdentityNotFound()
            context = await repo.access(actor, claim.type_id)
            ensure_open(context.settings, "updateState")
            if (context.guest and not actor.public) and context.bound_type_id != claim.type_id:
                raise IdentityNotFound()
            change = await repo.set_status(
                claim.record_id, target, allowed, actor.user_id, datetime.now(UTC), actor.user_id
            )
            if change is None:
                raise IdentityNotFound()
            await repo.audit(
                actor, claim, "data.claim.result", correlation_id, user.state.principal_type
            )
            await work.commit()
            return change
