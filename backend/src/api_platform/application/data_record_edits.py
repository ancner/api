"""Replace, delete and look up records on editable routes (ADR-047 R2).

Records are encrypted, so an edit is read-decrypt-change-encrypt-write: the decrypted work
happens outside any transaction, and the final write is a compare-and-swap on the record's
``version`` so concurrent edits never overwrite each other silently. The dedup fingerprint is
recomputed for the new content and stays unique per model.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from api_platform.application.data_crypto import (
    DataProtector,
    DataUnavailableError,
    PayloadContext,
)
from api_platform.application.data_queries import PayloadDecoder
from api_platform.application.data_records import (
    DataConflict,
    RecordCandidate,
    RecordMetadata,
    active,
)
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

Replacement = Literal["replaced", "stale", "duplicate", "nonce"]
ADMIN_ROLES = frozenset({"super_admin", "admin"})
Build = Callable[[dict[str, Json]], dict[str, Json]]


class EditRepository(DataIdentityRepository, Protocol):
    async def type(self, identifier: UUID) -> DataType | None: ...
    async def source(self, record_id: UUID) -> RecordCandidate | None: ...
    async def replace(
        self, candidate: RecordCandidate, expected_version: int, now: datetime
    ) -> Replacement: ...
    async def by_fingerprint(self, type_id: UUID, fingerprint: bytes) -> UUID | None: ...
    async def delete_records(self, type_id: UUID, ids: list[UUID]) -> int: ...
    async def clear_records(self, type_id: UUID) -> int: ...
    async def audit(
        self,
        actor: DataActor,
        principal: str,
        action: str,
        target: UUID,
        details: dict[str, object],
        request_id: str,
    ) -> None: ...


class EditWork(UnitOfWork, Protocol):
    @property
    def edits(self) -> EditRepository: ...


class RecordEditService:
    def __init__(
        self,
        factory: Callable[[], EditWork],
        protector: DataProtector,
        canonicalizer: Canonicalizer,
        decoder: PayloadDecoder,
    ) -> None:
        self._factory, self._protector = factory, protector
        self._canonicalizer, self._decoder = canonicalizer, decoder

    async def locate(
        self, actor: DataActor, type_id: UUID, payload: dict[str, Json]
    ) -> UUID | None:
        """The record this content would collide with under the model's dedup rule, if any."""
        async with self._factory() as work:
            await authorize(work.edits, actor, action="data.read")
            snapshot = await work.edits.type(type_id)
            if snapshot is None:
                raise IdentityNotFound()
            if snapshot.dedup_key_id is None:
                raise DataUnavailableError()
        validate_payload(payload)
        digest = self._protector.fingerprint(
            snapshot.policy, payload, type_id, actor.user_id, snapshot.dedup_key_id
        )
        async with self._factory() as work:
            await authorize(work.edits, actor, action="data.read")
            return await work.edits.by_fingerprint(type_id, digest)

    async def edit(
        self,
        actor: DataActor,
        type_id: UUID,
        record_id: UUID,
        build: Build,
        expected_version: int | None,
        request_id: str,
        *,
        guest: bool,
        any_owner: bool = False,
    ) -> RecordMetadata:
        """Change one record's content. ``build`` maps the current content to the new one.

        Without ``expected_version`` a lost race is retried on the fresh content; with it the
        caller learns about the conflict (409) instead."""
        for _ in range(4):
            async with self._factory() as work:
                user = await authorize(work.edits, actor, action="data.submit")
                snapshot = await work.edits.type(type_id)
                if snapshot is None:
                    raise IdentityNotFound()
                active(snapshot)
                source = await work.edits.source(record_id)
                if source is None or source.metadata.type_id != type_id:
                    raise IdentityNotFound()
                # Managers and guests the route admits may touch any record; others their own.
                everyone = guest or any_owner or (not actor.token and user.role in ADMIN_ROLES)
                if not everyone and source.metadata.owner_id != actor.user_id:
                    raise IdentityNotFound()
            current = source.metadata
            if expected_version is not None and current.version != expected_version:
                raise DataConflict("DATA_VERSION_CONFLICT")
            assert snapshot.dedup_key_id is not None
            plaintext = self._protector.decrypt(source.encrypted, source.context)
            try:
                old = self._decoder(plaintext)
            except DataValidationError:
                raise DataUnavailableError() from None
            new = build(old)
            validate_payload(new)
            digest = self._protector.fingerprint(
                snapshot.policy, new, type_id, current.owner_id, snapshot.dedup_key_id
            )
            projection = snapshot.policy.project(new)
            encoded = self._canonicalizer.encode(new)
            if len(encoded) > 65536:
                raise DataValidationError()
            context = PayloadContext(
                record_id,
                type_id,
                current.owner_id,
                digest,
                self._protector.active_encryption_key_id,
                snapshot.dedup_key_id,
            )
            encrypted = self._protector.encrypt(encoded, context)
            now = datetime.now(UTC)
            changed = replace(
                current, projection=projection, version=current.version + 1, updated_at=now
            )
            async with self._factory() as work:
                user = await authorize(work.edits, actor, action="data.submit")
                latest = await work.edits.type(type_id)
                if latest is None:
                    raise IdentityNotFound()
                active(latest)
                if latest != snapshot:
                    raise DataPolicyChanged()
                outcome = await work.edits.replace(
                    RecordCandidate(changed, context, encrypted), current.version, now
                )
                if outcome == "replaced":
                    await work.edits.audit(
                        actor,
                        user.state.principal_type,
                        "data.record.update",
                        record_id,
                        {"seq": current.seq, "version": changed.version},
                        request_id,
                    )
                    await work.commit()
                    return changed
                if outcome == "duplicate":
                    raise DataConflict("DATA_DUPLICATE")
                if outcome == "stale" and expected_version is not None:
                    raise DataConflict("DATA_VERSION_CONFLICT")
                # Lost a race (or a nonce collided): the transaction rolls back, try again.
        raise DataConflict("DATA_VERSION_CONFLICT")

    async def require_manager(self, actor: DataActor) -> None:
        """Raise unless the caller is an administrator working from a signed-in session."""
        async with self._factory() as work:
            await authorize(work.edits, actor, manage=True)

    async def delete(
        self, actor: DataActor, type_id: UUID, ids: list[UUID], request_id: str
    ) -> int:
        """Remove records, with their state and claim history. Managers only."""
        async with self._factory() as work:
            user = await authorize(work.edits, actor, manage=True)
            removed = await work.edits.delete_records(type_id, ids)
            await work.edits.audit(
                actor,
                user.state.principal_type,
                "data.record.delete",
                type_id,
                {"count": removed},
                request_id,
            )
            await work.commit()
        return removed

    async def clear(self, actor: DataActor, type_id: UUID, request_id: str) -> int:
        """Remove every record of one model (the numbering keeps counting). Managers only."""
        async with self._factory() as work:
            user = await authorize(work.edits, actor, manage=True)
            if await work.edits.type(type_id) is None:
                raise IdentityNotFound()
            removed = await work.edits.clear_records(type_id)
            await work.edits.audit(
                actor,
                user.state.principal_type,
                "data.record.clear",
                type_id,
                {"count": removed},
                request_id,
            )
            await work.commit()
        return removed
