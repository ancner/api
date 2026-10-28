"""Authorized metadata queries and audit-before-delivery payload reads."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol
from uuid import UUID

from api_platform.application.data_crypto import DataProtector, DataUnavailableError
from api_platform.application.data_records import RecordCandidate, RecordMetadata
from api_platform.application.data_states import STATUSES, Status
from api_platform.application.data_types import DataActor, DataIdentityRepository, authorize
from api_platform.application.identity_tokens import IdentityForbidden, IdentityNotFound, TokenUser
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.data_rules import DataValidationError, Json


@dataclass(frozen=True)
class RecordFilter:
    page: int = 1
    page_size: int = 20
    type_id: UUID | None = None
    owner_id: UUID | None = None
    submission_id: UUID | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None
    status: Status | None = None
    # Equality on the model's list-display fields, e.g. (("phone", "1380000"),).
    where: tuple[tuple[str, str | int | float | bool], ...] = ()
    # Keyword over the list-display fields; ``after`` pages by record number (export).
    search: str | None = None
    after: int | None = None
    # Every model of one route, and newest-first ordering, for the admin data list.
    route_id: UUID | None = None
    descending: bool = False

    def validate(self) -> None:
        if (
            type(self.page) is not int
            or type(self.page_size) is not int
            or not 1 <= self.page <= 999999999
            or not 1 <= self.page_size <= 100
        ):
            raise DataValidationError()
        for value in (self.type_id, self.owner_id, self.submission_id, self.route_id):
            if value is not None and not isinstance(value, UUID):
                raise DataValidationError()
        if self.submission_id is not None and self.submission_id.version != 4:
            raise DataValidationError()
        if self.status is not None and self.status not in STATUSES:
            raise DataValidationError()
        if self.search is not None and not 1 <= len(self.search) <= 100:
            raise DataValidationError()
        if self.after is not None and (type(self.after) is not int or self.after < 0):
            raise DataValidationError()
        if len(self.where) > 4 or any(
            not isinstance(key, str)
            or not 1 <= len(key) <= 64
            or not isinstance(value, str | int | float | bool)
            or (isinstance(value, str) and len(value) > 1000)
            for key, value in self.where
        ):
            raise DataValidationError()
        for timestamp in (self.created_from, self.created_to):
            if timestamp is not None and (
                not isinstance(timestamp, datetime)
                or timestamp.tzinfo is None
                or timestamp.utcoffset() is None
            ):
                raise DataValidationError()
        if self.created_from and self.created_to and self.created_from >= self.created_to:
            raise DataValidationError()


def owner_boundary(user: TokenUser, actor: DataActor, *, payload: bool = False) -> UUID | None:
    # These are the approved fixed-role upper bounds, not custom ACL inference.
    all_roles = {"super_admin"} if payload else {"super_admin", "admin"}
    return None if not actor.token and user.role in all_roles else actor.user_id


class QueryRepository(DataIdentityRepository, Protocol):
    async def page(self, filters: RecordFilter) -> tuple[list[RecordMetadata], int]: ...
    async def get(self, identifier: UUID, owner: UUID | None) -> RecordMetadata | None: ...
    async def encrypted(self, identifier: UUID, owner: UUID | None) -> RecordCandidate | None: ...
    async def audit(
        self, actor: UUID, metadata: RecordMetadata, principal: str, request_id: str
    ) -> None: ...


class QueryWork(UnitOfWork, Protocol):
    @property
    def queries(self) -> QueryRepository: ...


class PayloadDecoder(Protocol):
    def __call__(self, value: bytes, /) -> dict[str, Json]: ...


class RecordQueryService:
    def __init__(
        self, factory: Callable[[], QueryWork], protector: DataProtector, decoder: PayloadDecoder
    ) -> None:
        self._factory, self._protector, self._decoder = factory, protector, decoder

    async def page(
        self, actor: DataActor, filters: RecordFilter, *, unbounded: bool = False
    ) -> tuple[list[RecordMetadata], int]:
        filters.validate()
        async with self._factory() as work:
            user = await authorize(work.queries, actor, action="data.read")
            owner = None if unbounded else owner_boundary(user, actor)
            if owner is not None and filters.owner_id not in {None, owner}:
                raise IdentityForbidden()
            # An unqualified submission-id lookup recovers this caller's own request.
            owner = owner or filters.owner_id or (actor.user_id if filters.submission_id else None)
            values = await work.queries.page(replace(filters, owner_id=owner))
            await authorize(work.queries, actor, action="data.read")
            return values

    async def get(
        self, actor: DataActor, identifier: UUID, *, unbounded: bool = False
    ) -> RecordMetadata:
        async with self._factory() as work:
            user = await authorize(work.queries, actor, action="data.read")
            value = await work.queries.get(
                identifier, None if unbounded else owner_boundary(user, actor)
            )
            if value is None:
                raise IdentityNotFound()
            await authorize(work.queries, actor, action="data.read")
            return value

    async def payload(
        self, actor: DataActor, identifier: UUID, request_id: str, *, unbounded: bool = False
    ) -> dict[str, Json]:
        """``unbounded`` lifts the own-records boundary for guests a route explicitly admits."""

        def boundary(user: TokenUser) -> UUID | None:
            return None if unbounded else owner_boundary(user, actor, payload=True)

        async with self._factory() as work:
            user = await authorize(work.queries, actor, action="data.payload.read")
            snapshot = await work.queries.encrypted(identifier, boundary(user))
            if snapshot is None:
                raise IdentityNotFound()
        # Immutable payload is decrypted with no database locks; current authority is rechecked.
        plaintext = self._protector.decrypt(snapshot.encrypted, snapshot.context)
        try:
            decoded = self._decoder(plaintext)
        except DataValidationError:
            raise DataUnavailableError() from None
        async with self._factory() as work:
            user = await authorize(work.queries, actor, action="data.payload.read")
            current = await work.queries.encrypted(identifier, boundary(user))
            if current is None:
                raise IdentityNotFound()
            if current != snapshot:
                raise DataUnavailableError()
            await authorize(work.queries, actor, action="data.payload.read")
            await work.queries.audit(
                actor.user_id, current.metadata, user.state.principal_type, request_id
            )
            await work.commit()
        return decoded
