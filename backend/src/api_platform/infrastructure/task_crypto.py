"""Independent task material/AAD; shares only the approved crypto primitives and binding domain."""

import hashlib
import hmac
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from api_platform.application.task_crypto import TaskCiphertext, TaskPayloadContext
from api_platform.domain.data_rules import Canonicalizer, Json
from api_platform.domain.task_rules import (
    TaskUnavailableError,
    TaskValidationError,
    encode_task_payload,
)
from api_platform.infrastructure.data_json import decode_payload


@dataclass(frozen=True, repr=False)
class TaskKeyRing:
    keys: Mapping[str, bytes] = field(repr=False)
    active_id: str

    def __repr__(self) -> str:
        return "<TaskKeyRing redacted>"

    def __post_init__(self) -> None:
        materials: list[bytes] = []
        if not self.keys or self.active_id not in self.keys:
            raise TaskUnavailableError()
        for key_id, material in self.keys.items():
            if (
                not isinstance(key_id, str)
                or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key_id) is None
                or not isinstance(material, bytes)
                or len(material) != 32
                or any(hmac.compare_digest(material, other) for other in materials)
            ):
                raise TaskUnavailableError()
            materials.append(material)
        object.__setattr__(self, "keys", MappingProxyType(dict(self.keys)))

    def key(self, key_id: str) -> bytes:
        if key_id not in self.keys:
            raise TaskUnavailableError()
        return self.keys[key_id]

    def binding_digest(self, key_id: str) -> bytes:
        return hashlib.sha256(b"api-data-key-binding-v1\x00" + self.key(key_id)).digest()


class AeadTaskProtector:
    def __init__(self, keys: TaskKeyRing, canonicalizer: Canonicalizer) -> None:
        self._keys = keys
        self._canonicalizer = canonicalizer

    @property
    def active_key_id(self) -> str:
        return self._keys.active_id

    def _aad(self, context: TaskPayloadContext) -> bytes:
        return self._canonicalizer.encode(
            {
                "purpose": "api-task-payload-v1",
                "task_id": str(context.task_id),
                "device_id": str(context.device_id),
                "task_type": context.task_type,
                "task_version": context.task_version,
                "kind": context.kind,
                "instance_id": str(context.instance_id) if context.instance_id else None,
                "report_id": str(context.report_id) if context.report_id else None,
                "key_id": context.key_id,
                "format": context.format,
            }
        )

    def encrypt(self, payload: dict[str, Json], context: TaskPayloadContext) -> TaskCiphertext:
        plaintext = encode_task_payload(self._canonicalizer, payload, context.kind)
        nonce = secrets.token_bytes(12)
        return TaskCiphertext(
            nonce,
            AESGCM(self._keys.key(context.key_id)).encrypt(nonce, plaintext, self._aad(context)),
        )

    def decrypt(self, value: TaskCiphertext, context: TaskPayloadContext) -> dict[str, Json]:
        try:
            if len(value.nonce) != 12 or not 16 <= len(value.ciphertext) <= 8208:
                raise TaskUnavailableError()
            plaintext = AESGCM(self._keys.key(context.key_id)).decrypt(
                value.nonce, value.ciphertext, self._aad(context)
            )
            payload = decode_payload(plaintext)
            if encode_task_payload(self._canonicalizer, payload, context.kind) != plaintext:
                raise TaskUnavailableError()
            return payload
        except (InvalidTag, ValueError, TaskValidationError):
            raise TaskUnavailableError() from None
