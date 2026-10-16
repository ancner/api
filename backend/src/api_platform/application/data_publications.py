"""Manual publication: decrypt outside locks, recheck and audit atomically."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from api_platform.application.data_crypto import DataProtector, DataUnavailableError
from api_platform.application.data_queries import PayloadDecoder
from api_platform.application.data_records import RecordCandidate
from api_platform.application.data_types import (
    DataActor,
    DataIdentityRepository,
    DataType,
    authorize,
)
from api_platform.application.identity_tokens import IdentityNotFound
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.data_rules import DataPolicy, DataValidationError, Json

PublicationStatus = Literal["published", "withdrawn"]


class PublicationConflict(ValueError):
    def __init__(
        self,
        code: Literal[
            "DATA_PUBLICATION_CONFLICT", "DATA_PUBLICATION_DUPLICATE", "DATA_ALREADY_ALLOCATED"
        ] = "DATA_PUBLICATION_CONFLICT",
    ) -> None:
        self.code = code
        super().__init__("Publication request conflict")


@dataclass(frozen=True)
class Publication:
    record_id: UUID
    type_id: UUID
    status: PublicationStatus
    revision: int
    created_at: datetime
    updated_at: datetime
    creator_id: UUID = field(repr=False)
    last_actor_id: UUID = field(repr=False)
    fingerprint: bytes = field(repr=False)


@dataclass(frozen=True)
class PublicationFilter:
    page: int = 1
    page_size: int = 20
    type_id: UUID | None = None
    status: PublicationStatus | None = None

    def validate(self) -> None:
        if (
            type(self.page) is not int
            or not 1 <= self.page <= 999999999
            or type(self.page_size) is not int
            or not 1 <= self.page_size <= 100
            or (self.type_id is not None and not isinstance(self.type_id, UUID))
            or self.status not in {None, "published", "withdrawn"}
        ):
            raise DataValidationError()


class DistributionProtector(DataProtector, Protocol):
    def distribution_fingerprint(
        self, policy: DataPolicy, payload: dict[str, Json], type_id: UUID, key_id: str
    ) -> bytes: ...


class PublicationRepository(DataIdentityRepository, Protocol):
    async def source(self, identifier: UUID) -> RecordCandidate | None: ...
    async def type(self, identifier: UUID) -> DataType | None: ...
    async def get(self, identifier: UUID, *, lock: bool = False) -> Publication | None: ...
    async def page(self, filters: PublicationFilter) -> tuple[list[Publication], int]: ...
    async def allocated(self, identifier: UUID) -> bool: ...
    async def create(self, value: Publication) -> None: ...
    async def update(self, value: Publication) -> None: ...
    async def audit(self, actor: DataActor, value: Publication, request_id: str) -> None: ...


class PublicationWork(UnitOfWork, Protocol):
    @property
    def publications(self) -> PublicationRepository: ...


class PublicationService:
    def __init__(
        self,
        factory: Callable[[], PublicationWork],
        protector: DistributionProtector,
        decoder: PayloadDecoder,
    ) -> None:
        self._factory, self._protector, self._decoder = factory, protector, decoder

    async def preflight(self, actor: DataActor) -> None:
        async with self._factory() as work:
            await authorize(work.publications, actor, action="data.publish.manage")

    async def page(
        self, actor: DataActor, filters: PublicationFilter
    ) -> tuple[list[Publication], int]:
        filters.validate()
        async with self._factory() as work:
            await authorize(work.publications, actor, action="data.publish.manage")
            result = await work.publications.page(filters)
            await authorize(work.publications, actor, action="data.publish.manage")
            return result

    async def get(self, actor: DataActor, identifier: UUID) -> Publication:
        async with self._factory() as work:
            await authorize(work.publications, actor, action="data.publish.manage")
            result = await work.publications.get(identifier)
            if result is None:
                raise IdentityNotFound()
            await authorize(work.publications, actor, action="data.publish.manage")
            return result

    async def set_status(
        self,
        actor: DataActor,
        identifier: UUID,
        expected: int,
        target: PublicationStatus,
        request_id: str,
    ) -> tuple[Publication, bool]:
        if (
            type(expected) is not int
            or not 0 <= expected <= 2147483647
            or target not in {"published", "withdrawn"}
        ):
            raise DataValidationError()
        # Every actual publication is tied to the immutable source and frozen policy.
        async with self._factory() as work:
            repo = work.publications
            await authorize(repo, actor, action="data.publish.manage")
            snapshot = await repo.source(identifier)
            if snapshot is None:
                raise IdentityNotFound()
            policy = await repo.type(snapshot.metadata.type_id)
            if policy is None or policy.frozen_at is None or policy.dedup_key_id is None:
                raise DataUnavailableError()
            if target == "published":
                await authorize(repo, actor, action="data.payload.read")
        digest: bytes | None = None
        if target == "published":
            plaintext = self._protector.decrypt(snapshot.encrypted, snapshot.context)
            try:
                decoded = self._decoder(plaintext)
                digest = self._protector.distribution_fingerprint(
                    policy.policy, decoded, policy.id, policy.dedup_key_id
                )
            except DataValidationError:
                raise DataUnavailableError() from None
        async with self._factory() as work:
            repo = work.publications
            await authorize(repo, actor, action="data.publish.manage")
            current_type = await repo.type(policy.id)
            if current_type != policy or await repo.source(identifier) != snapshot:
                raise DataUnavailableError()
            if target == "published":
                await authorize(repo, actor, action="data.payload.read")
            current = await repo.get(identifier, lock=True)
            if current is None:
                if expected != 0 or target != "published" or digest is None:
                    raise PublicationConflict()
                now = datetime.now(UTC)
                value = Publication(
                    identifier, policy.id, target, 1, now, now, actor.user_id, actor.user_id, digest
                )
                await repo.create(value)
            else:
                if current.revision != expected:
                    raise PublicationConflict()
                if digest is not None and digest != current.fingerprint:
                    raise DataUnavailableError()
                if target == "withdrawn" and await repo.allocated(identifier):
                    raise PublicationConflict("DATA_ALREADY_ALLOCATED")
                if current.status == target:
                    return current, False
                if current.revision == 2147483647:
                    raise PublicationConflict()
                value = replace(
                    current,
                    status=target,
                    revision=expected + 1,
                    updated_at=datetime.now(UTC),
                    last_actor_id=actor.user_id,
                )
                await repo.update(value)
            await authorize(repo, actor, action="data.publish.manage")
            await repo.audit(actor, value, request_id)
            await work.commit()
            return value, current is None
