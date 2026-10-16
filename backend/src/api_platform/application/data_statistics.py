"""Bounded metadata aggregates with the existing credential and visibility rules."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol
from uuid import UUID

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_queries import owner_boundary
from api_platform.application.data_types import DataActor, DataIdentityRepository, authorize
from api_platform.application.identity_tokens import IdentityForbidden
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.data_rules import DataValidationError

StatisticKind = Literal["records", "publications", "claims"]
MAX_COUNT = 9007199254740991


@dataclass(frozen=True)
class StatisticFilter:
    created_from: datetime
    created_to: datetime
    type_id: UUID | None = None
    owner_id: UUID | None = None

    def validate(self, kind: StatisticKind) -> None:
        if kind not in {"records", "publications", "claims"}:
            raise DataValidationError()
        for value in (self.created_from, self.created_to):
            if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                raise DataValidationError()
        try:
            span = self.created_to.astimezone(UTC) - self.created_from.astimezone(UTC)
        except OverflowError:
            raise DataValidationError() from None
        if not timedelta(0) < span <= timedelta(days=31):
            raise DataValidationError()
        for identifier in (self.type_id, self.owner_id):
            if identifier is not None and not isinstance(identifier, UUID):
                raise DataValidationError()
        if kind != "records" and (
            self.owner_id is not None or (self.type_id is not None and self.type_id.version != 4)
        ):
            raise DataValidationError()


@dataclass(frozen=True)
class StatisticSnapshot:
    as_of: datetime
    counts: dict[str, int]

    def validate(self, kind: StatisticKind) -> None:
        keys = {
            "records": {"total"},
            "publications": {"total", "published", "withdrawn"},
            "claims": {"total", "allocated", "no_candidate"},
        }[kind]
        if (
            set(self.counts) != keys
            or any(
                type(value) is not int or not 0 <= value <= MAX_COUNT
                for value in self.counts.values()
            )
            or self.as_of.tzinfo is None
            or self.as_of.utcoffset() is None
            or (
                kind != "records"
                and self.counts["total"]
                != sum(value for key, value in self.counts.items() if key != "total")
            )
        ):
            raise DataUnavailableError()


class StatisticRepository(DataIdentityRepository, Protocol):
    async def aggregate(
        self, kind: StatisticKind, filters: StatisticFilter, subject: UUID | None
    ) -> StatisticSnapshot: ...


class StatisticWork(UnitOfWork, Protocol):
    @property
    def statistics(self) -> StatisticRepository: ...


class StatisticService:
    def __init__(self, factory: Callable[[], StatisticWork]) -> None:
        self._factory = factory

    async def query(
        self, actor: DataActor, kind: StatisticKind, filters: StatisticFilter
    ) -> tuple[StatisticSnapshot, Literal["self", "all"]]:
        filters.validate(kind)
        action: Literal["data.read", "data.publish.manage", "data.claim.read"] = (
            "data.read"
            if kind == "records"
            else "data.publish.manage"
            if kind == "publications"
            else "data.claim.read"
        )
        async with self._factory() as work:
            user = await authorize(work.statistics, actor, action=action)
            subject = actor.user_id if kind == "claims" else None
            if kind == "records":
                boundary = owner_boundary(user, actor)
                if boundary is not None and filters.owner_id not in {None, boundary}:
                    raise IdentityForbidden()
                subject = boundary or filters.owner_id
                filters = replace(filters, owner_id=subject)
            result = await work.statistics.aggregate(kind, filters, subject)
            result.validate(kind)
            await authorize(work.statistics, actor, action=action)
            return result, "all" if subject is None else "self"
