"""Ports and bound metadata for authenticated business-payload protection."""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from api_platform.domain.data_rules import DataPolicy, Json


class DataUnavailableError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Data protection unavailable")


@dataclass(frozen=True, repr=False)
class PayloadContext:
    record_id: UUID
    type_id: UUID
    owner_id: UUID
    fingerprint: bytes
    encryption_key_id: str
    dedup_key_id: str
    format_version: str = "aes256gcm-1"


@dataclass(frozen=True, repr=False)
class EncryptedPayload:
    nonce: bytes
    ciphertext: bytes


class DataProtector(Protocol):
    @property
    def active_encryption_key_id(self) -> str: ...

    def fingerprint(
        self,
        policy: DataPolicy,
        payload: dict[str, Json],
        type_id: UUID,
        owner_id: UUID,
        key_id: str,
    ) -> bytes: ...

    def encrypt(self, plaintext: bytes, context: PayloadContext) -> EncryptedPayload: ...

    def decrypt(self, encrypted: EncryptedPayload, context: PayloadContext) -> bytes: ...
