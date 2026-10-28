from uuid import uuid4

from api_platform.application.identity_tokens import SealedToken
from api_platform.infrastructure.credentials import issue_credential
from api_platform.infrastructure.data_crypto import KeyRing
from api_platform.infrastructure.token_vault import AeadTokenVault


def _ring(active: str = "k1", *, extra: bool = False) -> KeyRing:
    encryption = {"k1": b"\x01" * 32}
    if extra:
        encryption["k2"] = b"\x03" * 32
    return KeyRing(encryption, {"d1": b"\x02" * 32}, active, "d1")


def test_token_round_trips_and_ciphertext_does_not_contain_it() -> None:
    vault = AeadTokenVault(_ring())
    credential = issue_credential("api_token")
    sealed = vault.seal(credential.id, credential.value)
    assert credential.value.encode() not in sealed.ciphertext
    assert credential.value.split(".")[2].encode() not in sealed.ciphertext
    assert vault.unseal(credential.id, sealed) == credential.value
    assert vault.seal(credential.id, credential.value).nonce != sealed.nonce


def test_ciphertext_is_bound_to_its_token_and_key() -> None:
    vault = AeadTokenVault(_ring(extra=True))
    credential = issue_credential("api_token")
    sealed = vault.seal(credential.id, credential.value)
    assert vault.unseal(uuid4(), sealed) is None
    assert vault.unseal(credential.id, SealedToken("k2", sealed.nonce, sealed.ciphertext)) is None
    tampered = SealedToken(sealed.key_id, sealed.nonce, sealed.ciphertext[:-1] + b"\x00")
    assert vault.unseal(credential.id, tampered) is None
    assert vault.unseal(credential.id, SealedToken("missing", b"x" * 12, b"y" * 40)) is None


def test_old_tokens_remain_readable_after_the_active_key_changes() -> None:
    credential = issue_credential("api_token")
    sealed = AeadTokenVault(_ring("k1", extra=True)).seal(credential.id, credential.value)
    rotated = AeadTokenVault(_ring("k2", extra=True))
    assert rotated.unseal(credential.id, sealed) == credential.value
    assert rotated.seal(credential.id, credential.value).key_id == "k2"


def test_vault_key_is_not_the_payload_key() -> None:
    vault = AeadTokenVault(_ring())
    assert vault._key("k1") != b"\x01" * 32
