"""Encrypted, recoverable copy of an issued API Token (AES-256-GCM, domain-separated key).

The vault key is derived (HKDF-SHA256) from the data encryption key material, so it never
equals a payload key, and each ciphertext is bound to its token id and key id. Without data
keys configured there is no vault and tokens stay digest-only (shown once at issue time).
"""

import secrets
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.identity_tokens import SealedToken
from api_platform.infrastructure.data_crypto import KeyRing

_INFO = b"api-token-vault-v1"


class AeadTokenVault:
    def __init__(self, keys: KeyRing) -> None:
        self._keys = keys

    def _key(self, key_id: str) -> bytes:
        material = self._keys.key("encryption", key_id)
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_INFO).derive(material)

    @staticmethod
    def _aad(token_id: UUID, key_id: str) -> bytes:
        return _INFO + b"\x00" + token_id.bytes + key_id.encode("ascii")

    def seal(self, token_id: UUID, value: str) -> SealedToken:
        key_id = self._keys.active_encryption_id
        nonce = secrets.token_bytes(12)
        ciphertext = AESGCM(self._key(key_id)).encrypt(
            nonce, value.encode("ascii"), self._aad(token_id, key_id)
        )
        return SealedToken(key_id, nonce, ciphertext)

    def unseal(self, token_id: UUID, sealed: SealedToken) -> str | None:
        try:
            plain = AESGCM(self._key(sealed.key_id)).decrypt(
                sealed.nonce, sealed.ciphertext, self._aad(token_id, sealed.key_id)
            )
            return plain.decode("ascii")
        except (InvalidTag, ValueError, DataUnavailableError):
            return None
