"""Authorized metadata queries and audit-before-delivery payload reads."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol
from uuid import UUID

from api_platform.application.data_crypto import DataProtector, DataUnavailableError
from api_platform.application.data_records import RecordCandidate, RecordMetadata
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

    def validate(self) -> None:
        if (
            type(self.page) is not int
            or type(self.page_size) is not int
            or not 1 <= self.page <= 999999999
            or not 1 <= self.page_size <= 100
        ):
            raise DataValidationError()
        for value in (self.type_id, self.owner_id, self.submission_id):
            if value is not None and not isinstance(value, UUID):
                raise DataValidationError()
        if self.submission_id is not None and self.submission_id.version != 4:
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
        self, actor: DataActor, filters: RecordFilter
    ) -> tuple[list[RecordMetadata], int]:
        filters.validate()
        async with self._factory() as work:
            user = await authorize(work.queries, actor, action="data.read")
            owner = owner_boundary(user, actor)
            if owner is not None and filters.owner_id not in {None, owner}:
                raise IdentityForbidden()
            # An unqualified submission-id lookup recovers this caller's own request.
            owner = owner or filters.owner_id or (actor.user_id if filters.submission_id else None)
            values = await work.queries.page(replace(filters, owner_id=owner))
            await authorize(work.queries, actor, action="data.read")
            return values

    async def get(self, actor: DataActor, identifier: UUID) -> RecordMetadata:
        async with self._factory() as work:
            user = await authorize(work.queries, actor, action="data.read")
            value = await work.queries.get(identifier, owner_boundary(user, actor))
            if value is None:
                raise IdentityNotFound()
            await authorize(work.queries, actor, action="data.read")
            return value

    async def payload(self, actor: DataActor, identifier: UUID, request_id: str) -> dict[str, Json]:
        async with self._factory() as work:
            user = await authorize(work.queries, actor, action="data.payload.read")
            snapshot = await work.queries.encrypted(
                identifier, owner_boundary(user, actor, payload=True)
            )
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
            current = await work.queries.encrypted(
                identifier, owner_boundary(user, actor, payload=True)
            )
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
