"""Purpose-separated, high entropy opaque credentials. No recoverable storage."""

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID, uuid4

Purpose = Literal["refresh", "api_token"]
PREFIXES: dict[Purpose, str] = {"refresh": "rfr1", "api_token": "apt1"}


class InvalidCredential(ValueError):
    def __init__(self) -> None:
        super().__init__("Invalid credential")


@dataclass(frozen=True)
class OpaqueCredential:
    id: UUID
    digest: bytes = field(repr=False)
    value: str = field(repr=False)


def parse_credential(value: str, purpose: Purpose) -> OpaqueCredential:
    # Exact canonical spelling prevents multiple representations of the same secret.
    if len(value) != 85:
        raise InvalidCredential
    prefix, identifier, secret = value.split(".") if value.count(".") == 2 else ("", "", "")
    if prefix != PREFIXES[purpose] or not re.fullmatch(r"[A-Za-z0-9_-]{43}", secret):
        raise InvalidCredential
    try:
        uid = UUID(identifier)
        decoded = base64.urlsafe_b64decode(secret + "=")
    except ValueError:
        raise InvalidCredential from None
    if str(uid) != identifier or base64.urlsafe_b64encode(decoded).decode().rstrip("=") != secret:
        raise InvalidCredential
    return OpaqueCredential(uid, hashlib.sha256(value.encode("ascii")).digest(), value)


def issue_credential(purpose: Purpose) -> OpaqueCredential:
    secret = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    return parse_credential(f"{PREFIXES[purpose]}.{uuid4()}.{secret}", purpose)


def matches_digest(credential: OpaqueCredential, expected: bytes) -> bool:
    return len(expected) == 32 and hmac.compare_digest(credential.digest, expected)


def session_csrf(key: bytes, session_id: UUID, nonce: bytes) -> str:
    if len(key) < 32 or len(nonce) != 32:
        raise ValueError("Invalid CSRF key or nonce")
    digest = hmac.digest(key, b"api-csrf-v1\x00" + session_id.bytes + nonce, "sha256")
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")
