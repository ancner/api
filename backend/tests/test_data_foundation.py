"""Approved policy boundaries and cryptographic substitution/rotation protections."""

import base64
import json
from dataclasses import replace
from uuid import uuid4

import pytest

from api_platform.application.data_crypto import DataUnavailableError, PayloadContext
from api_platform.bootstrap.data_settings import DataSettings
from api_platform.domain.data_rules import (
    DataPolicy,
    DataValidationError,
    FieldRule,
    ProjectionRule,
    TypeLifecycle,
    lookup,
    validate_type_labels,
)
from api_platform.infrastructure.data_crypto import AeadDataProtector, KeyRing, parse_key_map
from api_platform.infrastructure.data_json import JcsCanonicalizer, decode_payload


@pytest.mark.parametrize(
    "body",
    [
        b'{"secret":1,"secret":2}',
        b'{"a":{"x":1,"x":2}}',
        b'{"a":NaN}',
        b'{"a":Infinity}',
        b'{"a":-Infinity}',
        b'{"a":9007199254740992}',
        b'{"a":9007199254740992.0}',
        b'{"a":9.007199254740993e15}',
        b'{"a":1e999}',
        b'{"a":1e-999}',
        b'{"a":"\\ud800"}',
        b'{"\\udfff":1}',
        b'{"a":"\\u0000"}',
        b'{"a":"\xff"}',
        b"[]",
        b'{"a":' + b"[" * 20 + b"0" + b"]" * 20 + b"}",
        b'{"a":[' + b"0," * 10000 + b"0]}",
        b'{"a":"' + b"a" * 65536 + b'"}',
    ],
    ids=[f"invalid-{index}" for index in range(18)],
)
def test_hostile_json_rejected_without_echo(body: bytes) -> None:
    with pytest.raises(DataValidationError, match="^Invalid data or policy$"):
        decode_payload(body)


@pytest.mark.parametrize("mantissa", ["1", "0", "-1"])
def test_unrepresentable_decimal_exponent_is_a_redacted_validation_error(mantissa: str) -> None:
    body = ('{"n":' + mantissa + "e99999999999999999999999999999999}").encode()
    with pytest.raises(DataValidationError, match="^Invalid data or policy$"):
        decode_payload(body)


def test_canonical_equivalence_and_exact_string_semantics() -> None:
    canonical = JcsCanonicalizer()
    first = decode_payload(b'{"z":1.0,"a":[1e0,true,"1"]}')
    second = decode_payload(b'{ "a" : [1,true,"1"], "z":1 }')
    assert canonical.encode(first) == canonical.encode(second) == b'{"a":[1,true,"1"],"z":1}'
    assert canonical.encode(decode_payload(b'{"n":9007199254740991}'))
    assert canonical.encode(decode_payload(b'{"n":-9007199254740991.0}'))
    values = [{"v": v} for v in (True, 1, "1", " A ", "a", "é", "e\u0301")]
    assert len({canonical.encode(value) for value in values}) == len(values)
    assert canonical.encode({"a": [1, 2]}) != canonical.encode({"a": [2, 1]})


def test_pointer_exact_escaping_and_arrays() -> None:
    payload = {"a/b": {"~": [False, {"": "value"}]}}
    assert lookup(payload, "/a~1b/~0/1/") == (True, "value")
    assert lookup(payload, "/a~1b/~0/0") == (True, False)
    for pointer in ("/a~1b/~0/01", "/a~1b/~0/-", "/a~1b/~0/" + "9" * 900):
        assert lookup(payload, pointer) == (False, None)
    for pointer in ("a", "", "/a~2", "/a~", "/a\x00", "/a\ud800"):
        with pytest.raises(DataValidationError):
            lookup(payload, pointer)


def test_field_policy_and_explicit_projection_boundaries() -> None:
    policy = DataPolicy(
        "fields",
        "owner",
        ("/account",),
        (FieldRule("/account", ("string",), min_length=1, max_length=20),),
        (ProjectionRule("region", "/region", True),),
    )
    first = decode_payload(b'{"account":"A","password":"secret","region":"west"}')
    second = decode_payload(b'{"account":"A","password":"changed","region":"east"}')
    assert policy.identity(first) == policy.identity(second)
    assert policy.project(first) == {"region": "west"}
    for payload in (
        {},
        {"account": None},
        {"account": ""},
        {"account": True},
        {"account": "a" * 21},
    ):
        with pytest.raises(DataValidationError):
            policy.identity(payload)
    with pytest.raises(DataValidationError):
        policy.project({"region": {"nested": "secret"}})
    with pytest.raises(DataValidationError):
        ProjectionRule("password", "/password", False)
    for mode, pointers in (
        ("fields", ()),
        ("fields", ("/a", "/a")),
        ("fields", tuple(f"/{i}" for i in range(9))),
        ("content", ("/a",)),
    ):
        with pytest.raises(DataValidationError):
            DataPolicy(mode, "owner", pointers)


def keys() -> KeyRing:
    # Test-only deterministic materials, never application defaults or actual credentials.
    return KeyRing({"e1": bytes(range(32))}, {"d1": bytes(range(32, 64))}, "e1", "d1")


def test_fingerprint_scope_type_and_bound_key() -> None:
    ring = keys()
    canonical = JcsCanonicalizer()
    protector = AeadDataProtector(ring, canonical)
    policy = DataPolicy("content", "owner")
    owner, other, type_id = uuid4(), uuid4(), uuid4()
    payload = {"account": "a", "secret": "test-only"}
    digest = protector.fingerprint(policy, payload, type_id, owner, "d1")
    assert len(digest) == 32
    assert digest != protector.fingerprint(policy, payload, type_id, other, "d1")
    assert digest != protector.fingerprint(policy, payload, uuid4(), owner, "d1")
    shared = replace(policy, scope="type")
    assert protector.fingerprint(shared, payload, type_id, owner, "d1") == (
        protector.fingerprint(shared, payload, type_id, other, "d1")
    )
    rotated = replace(ring, dedup={**ring.dedup, "d2": bytes(range(64, 96))}, active_dedup_id="d2")
    assert (
        AeadDataProtector(rotated, canonical).fingerprint(policy, payload, type_id, owner, "d1")
        == digest
    )
    with pytest.raises(DataUnavailableError):
        protector.fingerprint(policy, payload, type_id, owner, "missing")


def test_authenticated_roundtrip_nonce_and_metadata_substitution() -> None:
    protector = AeadDataProtector(keys(), JcsCanonicalizer())
    context = PayloadContext(uuid4(), uuid4(), uuid4(), bytes(32), "e1", "d1")
    plaintext = b'{"password":"synthetic-sensitive-content"}'
    encrypted = protector.encrypt(plaintext, context)
    assert len(encrypted.nonce) == 12
    assert plaintext not in encrypted.ciphertext
    assert protector.decrypt(encrypted, context) == plaintext
    assert protector.encrypt(plaintext, context).nonce != encrypted.nonce
    mutations = {
        "record_id": uuid4(),
        "type_id": uuid4(),
        "owner_id": uuid4(),
        "fingerprint": bytes([1]) * 32,
        "encryption_key_id": "missing",
        "dedup_key_id": "missing",
        "format_version": "unsupported",
    }
    for field, value in mutations.items():
        with pytest.raises(DataUnavailableError, match="^Data protection unavailable$"):
            protector.decrypt(encrypted, replace(context, **{field: value}))
    for damaged in (
        replace(encrypted, ciphertext=encrypted.ciphertext[:-1]),
        replace(encrypted, nonce=bytes(12)),
        replace(encrypted, nonce=b"short"),
    ):
        with pytest.raises(DataUnavailableError):
            protector.decrypt(damaged, context)
    assert "synthetic" not in repr(encrypted)
    assert "fingerprint" not in repr(context)
    assert repr(keys()) == "<KeyRing redacted>"


def test_encryption_rotation_preserves_old_decryption() -> None:
    original = keys()
    context = PayloadContext(uuid4(), uuid4(), uuid4(), bytes(32), "e1", "d1")
    ciphertext = AeadDataProtector(original, JcsCanonicalizer()).encrypt(b"test", context)
    rotated = replace(
        original,
        encryption={**original.encryption, "e2": bytes(range(64, 96))},
        active_encryption_id="e2",
    )
    assert AeadDataProtector(rotated, JcsCanonicalizer()).decrypt(ciphertext, context) == b"test"
    dropped = replace(rotated, encryption={"e2": rotated.encryption["e2"]})
    with pytest.raises(DataUnavailableError):
        AeadDataProtector(dropped, JcsCanonicalizer()).decrypt(ciphertext, context)


@pytest.mark.parametrize(
    "text",
    [
        "{}",
        "[]",
        '{"x":null}',
        '{"x":"not-base64"}',
        '{"x":"YWJj"}',
        '{"x":"YWJj","x":"YWJj"}',
        '{"bad id":"YWJj"}',
    ],
)
def test_invalid_key_config_redacted(text: str) -> None:
    with pytest.raises(DataUnavailableError, match="^Data protection unavailable$"):
        parse_key_map(text)


def test_cross_purpose_alias_rejected_and_bindings_are_stable() -> None:
    ring = keys()
    with pytest.raises(DataUnavailableError):
        replace(ring, dedup={"d1": ring.encryption["e1"]})
    with pytest.raises(DataUnavailableError):
        replace(ring, encryption={"e1": ring.encryption["e1"], "alias": ring.encryption["e1"]})
    assert ring.binding_digest("encryption", "e1") != ring.binding_digest("dedup", "d1")
    assert ring.binding_digest("encryption", "e1") == keys().binding_digest("encryption", "e1")


def test_opt_in_settings_do_not_supply_production_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "ENABLED",
        "ENCRYPTION_KEYS",
        "DEDUP_KEYS",
        "ACTIVE_ENCRYPTION_KEY_ID",
        "ACTIVE_DEDUP_KEY_ID",
    ):
        monkeypatch.delenv("API_DATA_" + name, raising=False)
    assert DataSettings().enabled is False
    with pytest.raises(DataUnavailableError):
        DataSettings(enabled=True).key_ring()
    ring = keys()
    encryption = json.dumps(
        {key: base64.b64encode(value).decode() for key, value in ring.encryption.items()}
    )
    dedup = json.dumps({key: base64.b64encode(value).decode() for key, value in ring.dedup.items()})
    monkeypatch.setenv("API_DATA_ENABLED", "true")
    monkeypatch.setenv("API_DATA_ENCRYPTION_KEYS", encryption)
    monkeypatch.setenv("API_DATA_DEDUP_KEYS", dedup)
    monkeypatch.setenv("API_DATA_ACTIVE_ENCRYPTION_KEY_ID", "e1")
    monkeypatch.setenv("API_DATA_ACTIVE_DEDUP_KEY_ID", "d1")
    settings = DataSettings()
    assert settings.key_ring().encryption == ring.encryption
    assert encryption not in repr(settings)


def test_type_lifecycle_freezes_definition_and_checks_revision() -> None:
    draft = TypeLifecycle().edit(1)
    active = draft.transition("active", 2)
    paused = active.transition("paused", 3)
    assert paused.transition("active", 4) == TypeLifecycle("active", 5)
    for state in (active, paused):
        with pytest.raises(DataValidationError):
            state.edit(state.revision)
        with pytest.raises(DataValidationError):
            state.transition("draft", state.revision)
    with pytest.raises(DataValidationError):
        draft.transition("active", 1)
    validate_type_labels("account_data", "账号数据")
    for code, name in (("A", "name"), ("ab", "name"), ("abc", ""), ("abc", "x\x00")):
        with pytest.raises(DataValidationError):
            validate_type_labels(code, name)


def test_key_registration_cli_refuses_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    from api_platform.bootstrap.register_data_keys import main

    assert main(["test-only-argument"]) == 2
    captured = capsys.readouterr()
    assert "test-only-argument" not in captured.err
