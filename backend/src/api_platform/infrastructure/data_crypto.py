"""AES-256-GCM and purpose-separated HMAC with redacted key containers."""

import base64
import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from api_platform.application.data_crypto import (
    DataUnavailableError,
    EncryptedPayload,
    PayloadContext,
)
from api_platform.domain.data_rules import Canonicalizer, DataPolicy, Json, validate_payload


def _key_id(value: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise DataUnavailableError()


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise DataUnavailableError()
        result[key] = value
    return result


def parse_key_map(text: str) -> Mapping[str, bytes]:
    try:
        values = json.loads(text, object_pairs_hook=_pairs)
        if not isinstance(values, dict) or not values:
            raise DataUnavailableError()
        result: dict[str, bytes] = {}
        for key_id, encoded in values.items():
            _key_id(key_id)
            if not isinstance(encoded, str):
                raise DataUnavailableError()
            material = base64.b64decode(encoded, validate=True)
            if len(material) != 32 or base64.b64encode(material).decode("ascii") != encoded:
                raise DataUnavailableError()
            result[key_id] = material
        return MappingProxyType(result)
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise DataUnavailableError() from None


@dataclass(frozen=True, repr=False)
class KeyRing:
    encryption: Mapping[str, bytes] = field(repr=False)
    dedup: Mapping[str, bytes] = field(repr=False)
    active_encryption_id: str
    active_dedup_id: str

    def __repr__(self) -> str:
        return "<KeyRing redacted>"

    def __post_init__(self) -> None:
        materials: list[bytes] = []
        for keys in (self.encryption, self.dedup):
            if not keys:
                raise DataUnavailableError()
            for key_id, material in keys.items():
                _key_id(key_id)
                if len(material) != 32 or any(
                    hmac.compare_digest(material, other) for other in materials
                ):
                    raise DataUnavailableError()
                materials.append(material)
        if (
            self.active_encryption_id not in self.encryption
            or self.active_dedup_id not in self.dedup
        ):
            raise DataUnavailableError()
        object.__setattr__(self, "encryption", MappingProxyType(dict(self.encryption)))
        object.__setattr__(self, "dedup", MappingProxyType(dict(self.dedup)))

    def binding_digest(self, purpose: str, key_id: str) -> bytes:
        material = self.key(purpose, key_id)
        # Common domain across purposes intentionally detects cross-purpose aliases.
        return hashlib.sha256(b"api-data-key-binding-v1\x00" + material).digest()

    def key(self, purpose: str, key_id: str) -> bytes:
        keys = self.encryption if purpose == "encryption" else self.dedup
        if purpose not in {"encryption", "dedup"} or key_id not in keys:
            raise DataUnavailableError()
        return keys[key_id]


class AeadDataProtector:
    def __init__(self, keys: KeyRing, canonicalizer: Canonicalizer) -> None:
        self._keys = keys
        self._canonicalizer = canonicalizer

    @property
    def keys(self) -> KeyRing:
        return self._keys

    @property
    def active_dedup_key_id(self) -> str:
        return self._keys.active_dedup_id

    @property
    def active_encryption_key_id(self) -> str:
        return self._keys.active_encryption_id

    def fingerprint(
        self,
        policy: DataPolicy,
        payload: dict[str, Json],
        type_id: UUID,
        owner_id: UUID,
        key_id: str,
    ) -> bytes:
        document: dict[str, Json] = {
            "purpose": "api-data-dedup-v1",
            "canonical_version": policy.canonical_version,
            "type_id": str(type_id),
            "scope": policy.scope,
            "mode": policy.mode,
            "owner_id": str(owner_id) if policy.scope == "owner" else None,
            "identity": policy.identity(payload),
        }
        return hmac.digest(
            self._keys.key("dedup", key_id), self._canonicalizer.encode(document), "sha256"
        )

    def distribution_fingerprint(
        self, policy: DataPolicy, payload: dict[str, Json], type_id: UUID, key_id: str
    ) -> bytes:
        validate_payload(payload)
        if len(self._canonicalizer.encode(payload)) > 65536:
            raise DataUnavailableError()
        document: dict[str, Json] = {
            "canonical_version": policy.canonical_version,
            "identity": policy.identity(payload),
            "mode": policy.mode,
            "type_id": str(type_id),
        }
        encoded = self._canonicalizer.encode(document)
        if len(encoded) > 65536:
            raise DataUnavailableError()
        return hmac.digest(
            self._keys.key("dedup", key_id), b"api-data-claim-dedup-v1\x00" + encoded, "sha256"
        )

    def _aad(self, context: PayloadContext) -> bytes:
        if context.format_version != "aes256gcm-1" or len(context.fingerprint) != 32:
            raise DataUnavailableError()
        return self._canonicalizer.encode(
            {
                "purpose": "api-data-payload-v1",
                "format": context.format_version,
                "record_id": str(context.record_id),
                "type_id": str(context.type_id),
                "owner_id": str(context.owner_id),
                "fingerprint": context.fingerprint.hex(),
                "encryption_key_id": context.encryption_key_id,
                "dedup_key_id": context.dedup_key_id,
            }
        )

    def encrypt(self, plaintext: bytes, context: PayloadContext) -> EncryptedPayload:
        if len(plaintext) > 65536:
            raise DataUnavailableError()
        key = self._keys.key("encryption", context.encryption_key_id)
        self._keys.key("dedup", context.dedup_key_id)
        nonce = secrets.token_bytes(12)
        return EncryptedPayload(nonce, AESGCM(key).encrypt(nonce, plaintext, self._aad(context)))

    def decrypt(self, encrypted: EncryptedPayload, context: PayloadContext) -> bytes:
        if len(encrypted.nonce) != 12 or not 16 <= len(encrypted.ciphertext) <= 65552:
            raise DataUnavailableError()
        key = self._keys.key("encryption", context.encryption_key_id)
        self._keys.key("dedup", context.dedup_key_id)
        try:
            return AESGCM(key).decrypt(encrypted.nonce, encrypted.ciphertext, self._aad(context))
        except (InvalidTag, ValueError):
            raise DataUnavailableError() from None
