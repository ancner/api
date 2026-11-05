"""Encrypt outside locks; authorize and persist one record plus audit atomically."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID, uuid4

from api_platform.application.data_crypto import (
    DataProtector,
    DataUnavailableError,
    EncryptedPayload,
    PayloadContext,
)
from api_platform.application.data_states import AccessContext, check_access, ensure_open
from api_platform.application.data_types import (
    DataActor,
    DataIdentityRepository,
    DataPolicyChanged,
    DataType,
    authorize,
)
from api_platform.application.identity_tokens import IdentityNotFound
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.data_rules import (
    Canonicalizer,
    DataValidationError,
    Json,
    validate_payload,
)

Insertion = Literal["inserted", "duplicate", "submission", "nonce"]


class DataConflict(ValueError):
    def __init__(
        self,
        code: Literal[
            "DATA_DUPLICATE",
            "DATA_SUBMISSION_CONFLICT",
            "DATA_TYPE_NOT_ACTIVE",
            "DATA_VERSION_CONFLICT",
        ],
    ) -> None:
        self.code = code
        super().__init__("Data request conflict")


@dataclass(frozen=True)
class RecordMetadata:
    id: UUID
    type_id: UUID
    owner_id: UUID
    submission_id: UUID
    created_at: datetime
    projection: dict[str, Json] = field(repr=False)
    # Lifecycle state lives in its own table; it must not affect snapshot comparisons.
    status: str = field(default="unused", compare=False)
    # Per-model auto-increment number shown to users (ADR-046 A).
    seq: int = field(default=0, compare=False)
    # Optimistic-lock counter and last change time (ADR-047 R2); both move on every edit.
    version: int = field(default=1, compare=False)
    updated_at: datetime | None = field(default=None, compare=False)


@dataclass(frozen=True, repr=False)
class RecordCandidate:
    metadata: RecordMetadata
    context: PayloadContext
    encrypted: EncryptedPayload


class RecordRepository(DataIdentityRepository, Protocol):
    async def type(self, identifier: UUID) -> DataType | None: ...
    async def insert(self, candidate: RecordCandidate) -> Insertion: ...
    async def next_sequence(self, type_id: UUID) -> int: ...
    async def access(self, actor: DataActor, type_id: UUID) -> AccessContext: ...
    async def audit(self, metadata: RecordMetadata, principal: str, request_id: str) -> None: ...


class RecordWork(UnitOfWork, Protocol):
    @property
    def records(self) -> RecordRepository: ...


def active(value: DataType) -> None:
    if value.status != "active":
        raise DataConflict("DATA_TYPE_NOT_ACTIVE")
    if value.frozen_at is None or value.dedup_key_id is None:
        raise DataUnavailableError()


class RecordService:
    def __init__(
        self,
        factory: Callable[[], RecordWork],
        protector: DataProtector,
        canonicalizer: Canonicalizer,
    ) -> None:
        self._factory, self._protector, self._canonicalizer = factory, protector, canonicalizer

    async def preflight(self, actor: DataActor) -> None:
        async with self._factory() as work:
            await authorize(work.records, actor, action="data.submit")

    async def submit(
        self,
        actor: DataActor,
        type_id: UUID,
        submission_id: UUID,
        payload: dict[str, Json],
        request_id: str,
    ) -> RecordMetadata:
        if submission_id.version != 4:
            raise DataValidationError()
        async with self._factory() as work:
            await authorize(work.records, actor, action="data.submit")
            snapshot = await work.records.type(type_id)
            if snapshot is None:
                raise IdentityNotFound()
            active(snapshot)
            first = await work.records.access(actor, type_id)
            ensure_open(first.settings, "create")
            check_access(first, actor, type_id, "submit")
        assert snapshot.dedup_key_id is not None
        validate_payload(payload)
        # Snapshot transaction is closed before validation, normalization and crypto.
        digest = self._protector.fingerprint(
            snapshot.policy, payload, type_id, actor.user_id, snapshot.dedup_key_id
        )
        projection = snapshot.policy.project(payload)
        plaintext = self._canonicalizer.encode(payload)
        if len(plaintext) > 65536:
            # Existing ciphertext byte limit also bounds expanded normalized representations.
            raise DataValidationError()
        identifier = uuid4()
        context = PayloadContext(
            identifier,
            type_id,
            actor.user_id,
            digest,
            self._protector.active_encryption_key_id,
            snapshot.dedup_key_id,
        )
        for _ in range(3):
            encrypted = self._protector.encrypt(plaintext, context)
            async with self._factory() as work:
                # Take the model's number first: every submit queues on this row lock before any
                # shared lock on the same row, so concurrent submits never deadlock upgrading one.
                seq = await work.records.next_sequence(type_id)
                await authorize(work.records, actor, action="data.submit")
                current = await work.records.type(type_id)
                if current is None:
                    raise IdentityNotFound()
                active(current)
                if current != snapshot:
                    raise DataPolicyChanged()
                again = await work.records.access(actor, type_id)
                ensure_open(again.settings, "create")
                check_access(again, actor, type_id, "submit")
                user = await authorize(work.records, actor, action="data.submit")
                metadata = RecordMetadata(
                    identifier,
                    type_id,
                    actor.user_id,
                    submission_id,
                    datetime.now(UTC),
                    projection,
                    seq=seq,
                )
                result = await work.records.insert(RecordCandidate(metadata, context, encrypted))
                if result == "submission":
                    raise DataConflict("DATA_SUBMISSION_CONFLICT")
                if result == "duplicate":
                    raise DataConflict("DATA_DUPLICATE")
                if result == "inserted":
                    await work.records.audit(metadata, user.state.principal_type, request_id)
                    await work.commit()
                    return metadata
                # Nonce retry exits and rolls back this whole short transaction first.
        raise DataUnavailableError()
