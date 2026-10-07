import asyncio
import hashlib
import threading
from datetime import UTC, datetime
from uuid import uuid4

import jwt
import pytest
from argon2 import extract_parameters
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from api_platform.domain.identity import InvalidPassword, normalize_username, validate_password
from api_platform.infrastructure.access_tokens import InvalidAccessToken, RS256AccessTokens
from api_platform.infrastructure.credentials import (
    InvalidCredential,
    issue_credential,
    matches_digest,
    parse_credential,
    session_csrf,
)
from api_platform.infrastructure.passwords import (
    Argon2Passwords,
    PasswordCapacityError,
    PasswordWorker,
)


@pytest.fixture(scope="module")
def key_pair() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return (
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode(),
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode(),
    )


@pytest.fixture
def signer(key_pair: tuple[str, str]) -> RS256AccessTokens:
    private, public = key_pair
    return RS256AccessTokens(
        private_key=private,
        public_keys={"current": public},
        active_kid="current",
        issuer="test-issuer",
        audience="test-audience",
    )


def claims() -> dict[str, object]:
    now = int(datetime.now(UTC).timestamp())
    return {
        "iss": "test-issuer",
        "aud": "test-audience",
        "sub": str(uuid4()),
        "sid": str(uuid4()),
        "jti": str(uuid4()),
        "iat": now,
        "nbf": now,
        "exp": now + 600,
        "token_use": "access",
    }


def test_access_round_trip(signer: RS256AccessTokens) -> None:
    user, session = uuid4(), uuid4()
    identity = signer.verify(signer.issue(user, session))
    assert identity.user_id == user and identity.session_id == session
    assert identity.expires_at - identity.issued_at == 600


@pytest.mark.parametrize(
    "field,value",
    [
        ("iss", "other"),
        ("aud", "other"),
        ("aud", ["test-audience"]),
        ("token_use", "refresh"),
        ("sub", "bad"),
        ("sid", "bad"),
        ("jti", "bad"),
        ("iat", True),
        ("iat", "1"),
        ("nbf", False),
        ("exp", "2000000000"),
        ("iat", float("inf")),
        ("exp", float("nan")),
        ("exp", 1),
    ],
)
def test_invalid_signed_claims(
    signer: RS256AccessTokens, key_pair: tuple[str, str], field: str, value: object
) -> None:
    body = claims()
    body[field] = value
    token = jwt.encode(
        body, key_pair[0], algorithm="RS256", headers={"kid": "current", "typ": "at+jwt"}
    )
    with pytest.raises(InvalidAccessToken):
        signer.verify(token)


@pytest.mark.parametrize(
    "name", ["iss", "aud", "sub", "sid", "jti", "iat", "nbf", "exp", "token_use"]
)
def test_missing_claims(signer: RS256AccessTokens, key_pair: tuple[str, str], name: str) -> None:
    body = claims()
    del body[name]
    token = jwt.encode(
        body, key_pair[0], algorithm="RS256", headers={"kid": "current", "typ": "at+jwt"}
    )
    with pytest.raises(InvalidAccessToken):
        signer.verify(token)


@pytest.mark.parametrize(
    "header",
    [
        {"kid": "unknown", "typ": "at+jwt"},
        {"kid": "../private.pem", "typ": "at+jwt"},
        {"kid": "current", "typ": "JWT"},
        {"kid": "current", "typ": "at+jwt", "jku": "https://invalid.example/key"},
    ],
)
def test_untrusted_headers(
    signer: RS256AccessTokens, key_pair: tuple[str, str], header: dict[str, str]
) -> None:
    token = jwt.encode(claims(), key_pair[0], algorithm="RS256", headers=header)
    with pytest.raises(InvalidAccessToken):
        signer.verify(token)


def test_algorithm_signature_and_time_rejection(
    signer: RS256AccessTokens, key_pair: tuple[str, str]
) -> None:
    for algorithm in ("none", "HS256"):
        token = jwt.encode(
            claims(),
            "" if algorithm == "none" else "x" * 32,
            algorithm=algorithm,
            headers={"kid": "current", "typ": "at+jwt"},
        )
        with pytest.raises(InvalidAccessToken):
            signer.verify(token)
    token = signer.issue(uuid4(), uuid4())
    head, body, signature = token.split(".")
    tampered = f"{head}.{body}.{'A' if signature[0] != 'A' else 'B'}{signature[1:]}"
    with pytest.raises(InvalidAccessToken):
        signer.verify(tampered)
    for alteration in (601, -60, 3600):
        body_claims = claims()
        if alteration == 601:
            body_claims["exp"] = int(body_claims["iat"]) + 601
        elif alteration == -60:
            for name in ("iat", "nbf", "exp"):
                body_claims[name] = int(body_claims[name]) - 700
        else:
            for name in ("iat", "nbf", "exp"):
                body_claims[name] = int(body_claims[name]) + alteration
        token = jwt.encode(
            body_claims, key_pair[0], algorithm="RS256", headers={"kid": "current", "typ": "at+jwt"}
        )
        with pytest.raises(InvalidAccessToken):
            signer.verify(token)


def test_key_rotation(key_pair: tuple[str, str], signer: RS256AccessTokens) -> None:
    new_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = new_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    public = (
        new_key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    old = signer.issue(uuid4(), uuid4())
    rotated = RS256AccessTokens(
        private_key=private,
        public_keys={"current": key_pair[1], "next": public},
        active_kid="next",
        issuer="test-issuer",
        audience="test-audience",
    )
    assert rotated.verify(old)
    assert rotated.verify(rotated.issue(uuid4(), uuid4()))
    removed = RS256AccessTokens(
        private_key=private,
        public_keys={"next": public},
        active_kid="next",
        issuer="test-issuer",
        audience="test-audience",
    )
    with pytest.raises(InvalidAccessToken):
        removed.verify(old)
    with pytest.raises(ValueError, match="configuration"):
        RS256AccessTokens(
            private_key=private,
            public_keys={"next": key_pair[1]},
            active_kid="next",
            issuer="test-issuer",
            audience="test-audience",
        )


def test_opaque_purpose_entropy_and_secret_safe_repr() -> None:
    first, second = issue_credential("refresh"), issue_credential("refresh")
    assert first.id != second.id and first.value != second.value
    assert parse_credential(first.value, "refresh") == first
    assert matches_digest(first, hashlib.sha256(first.value.encode()).digest())
    assert not matches_digest(first, second.digest)
    assert first.value not in repr(first) and first.digest.hex() not in repr(first)
    for value in (
        first.value.upper(),
        first.value + "=",
        "bad",
        first.value.replace("rfr1", "apt1"),
    ):
        with pytest.raises(InvalidCredential):
            parse_credential(value, "refresh")
    api = issue_credential("api_token")
    assert parse_credential(api.value, "api_token") == api
    with pytest.raises(InvalidCredential):
        parse_credential(api.value, "refresh")


def test_stable_csrf_binding() -> None:
    session, nonce, key = uuid4(), b"n" * 32, b"k" * 32
    token = session_csrf(key, session, nonce)
    assert token == session_csrf(key, session, nonce)
    assert token != session_csrf(key, uuid4(), nonce)
    assert token != session_csrf(b"j" * 32, session, nonce)
    assert token != session_csrf(key, session, b"o" * 32)
    with pytest.raises(ValueError):
        session_csrf(b"short", session, nonce)


@pytest.mark.parametrize(
    "value",
    ["x" * 14, "x" * 129, "abcdefghijklmno", "alice-with-long-password", "api-with-long-password"],
)
def test_password_policy_rejects(value: str) -> None:
    with pytest.raises(InvalidPassword) as failure:
        validate_password(value, "alice", frozenset({"abcdefghijklmno"}))
    assert value not in str(failure.value)


def test_password_policy_boundaries_and_username() -> None:
    assert normalize_username(" Alice_01 ") == "alice_01"
    for username in ("a", "你好用户", "a b", "_alice"):
        with pytest.raises(ValueError):
            normalize_username(username)
    for password in ("中" * 15, "中" * 128, "  spaces stay untrimmed  "):
        validate_password(password, "alice", frozenset())


async def test_argon2_round_trip_and_resource() -> None:
    worker = PasswordWorker()
    try:
        adapter = Argon2Passwords(worker)
        password = "  长期安全密码保持原样 with spaces  "
        first = await adapter.hash(password, "alice")
        second = await adapter.hash(password, "alice")
        assert first != second and password not in first
        parameters = extract_parameters(first)
        assert parameters.memory_cost >= 19456 and parameters.time_cost >= 2
        assert not adapter.needs_rehash(first)
        assert await adapter.verify(password, first)
        assert not await adapter.verify(password.strip(), first)
        assert not await adapter.verify(password, "invalid")
        # This entry is in the pinned resource and passes the length boundary.
        with pytest.raises(InvalidPassword):
            await adapter.hash("films+pic+galeries", "alice")
    finally:
        await worker.aclose()


async def test_cancelled_hash_does_not_free_running_slot() -> None:
    worker = PasswordWorker(running=1, waiting=0)
    started, release = threading.Event(), threading.Event()

    def slow() -> int:
        started.set()
        release.wait(timeout=5)
        return 1

    task = asyncio.create_task(worker.run(slow))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(PasswordCapacityError):
            await worker.run(lambda: 2)
        release.set()
    finally:
        release.set()
        await worker.aclose()


async def test_hash_queue_is_bounded_and_times_out() -> None:
    worker = PasswordWorker(running=1, waiting=1, wait_seconds=0.02)
    started, release = threading.Event(), threading.Event()

    def slow() -> int:
        started.set()
        release.wait(timeout=5)
        return 1

    active = asyncio.create_task(worker.run(slow))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        with pytest.raises(PasswordCapacityError):
            await worker.run(lambda: 2)
        release.set()
        assert await active == 1
        assert await worker.run(lambda: 3) == 3
    finally:
        release.set()
        await worker.aclose()


async def test_worker_shutdown_rejects_queued_hash_without_starting_it() -> None:
    worker = PasswordWorker(running=1, waiting=1)
    started, release = threading.Event(), threading.Event()

    def slow() -> int:
        started.set()
        release.wait(timeout=5)
        return 1

    active = asyncio.create_task(worker.run(slow))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        queued = asyncio.create_task(worker.run(lambda: 2))
        await asyncio.sleep(0)
        closing = asyncio.create_task(worker.aclose())
        await asyncio.sleep(0)
        release.set()
        assert await active == 1
        with pytest.raises(PasswordCapacityError):
            await queued
        await closing
    finally:
        release.set()
        await worker.aclose()
