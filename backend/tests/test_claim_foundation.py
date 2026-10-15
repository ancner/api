"""Frozen distribution protocol, bounded inputs and disabled feature authority."""

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from test_data_foundation import keys

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.identity_http import profile_summary
from api_platform.bootstrap.app import create_app
from api_platform.bootstrap.data_settings import DataSettings
from api_platform.domain.claim_rules import CLAIM_ACTIONS
from api_platform.domain.data_rules import DataPolicy, DataValidationError
from api_platform.infrastructure.data_crypto import AeadDataProtector
from api_platform.infrastructure.data_json import JcsCanonicalizer


def test_distribution_known_bytes_and_separation_from_ingestion():
    protector = AeadDataProtector(keys(), JcsCanonicalizer())
    type_id = UUID("11111111-1111-4111-8111-111111111111")
    policy = DataPolicy("fields", "owner", ("/account",))
    payload = {"account": "example", "secret": "test-only"}
    digest = protector.distribution_fingerprint(policy, payload, type_id, "d1")
    # Independent stdlib HMAC vector over literal protocol bytes, not production serialization.
    assert digest.hex() == "d912605fefbce24b5639ba6430ba00a40bed58d72692bb43bf1101197f063520"
    assert digest == protector.distribution_fingerprint(
        replace(policy, scope="type"), {**payload, "secret": "different"}, type_id, "d1"
    )
    for owner in (uuid4(), uuid4()):
        assert digest != protector.fingerprint(policy, payload, type_id, owner, "d1")
    assert digest != protector.distribution_fingerprint(policy, payload, uuid4(), "d1")
    assert digest != protector.distribution_fingerprint(
        policy, {**payload, "account": "other"}, type_id, "d1"
    )


def test_content_identity_key_order_array_order_unicode_and_bound_rotation():
    ring, canonical = keys(), JcsCanonicalizer()
    protector = AeadDataProtector(ring, canonical)
    policy, type_id = DataPolicy("content", "owner"), uuid4()
    payload = {"name": "é", "order": [1, 2]}
    digest = protector.distribution_fingerprint(policy, payload, type_id, "d1")
    assert digest == protector.distribution_fingerprint(
        replace(policy, scope="type"), {"order": [1, 2], "name": "é"}, type_id, "d1"
    )
    for other in ({"name": "e\u0301", "order": [1, 2]}, {"name": "é", "order": [2, 1]}):
        assert digest != protector.distribution_fingerprint(policy, other, type_id, "d1")
    rotated = replace(ring, dedup={**ring.dedup, "d2": bytes(range(64, 96))}, active_dedup_id="d2")
    assert digest == AeadDataProtector(rotated, canonical).distribution_fingerprint(
        policy, payload, type_id, "d1"
    )
    with pytest.raises(DataUnavailableError):
        protector.distribution_fingerprint(policy, payload, type_id, "missing")


@pytest.mark.parametrize("payload", [None, [], {"n": float("nan")}, {"n": 2**53}])
def test_internal_distribution_calls_cannot_bypass_json_bounds(payload):
    with pytest.raises(DataValidationError):
        AeadDataProtector(keys(), JcsCanonicalizer()).distribution_fingerprint(
            DataPolicy("content", "owner"), payload, uuid4(), "d1"
        )


def test_canonical_expansion_is_bounded_even_when_only_a_small_field_is_selected():
    with pytest.raises(DataUnavailableError):
        AeadDataProtector(keys(), JcsCanonicalizer()).distribution_fingerprint(
            DataPolicy("fields", "owner", ("/account",)),
            {"account": "small", "secret": "\x01" * 11000},
            uuid4(),
            "d1",
        )


@pytest.mark.parametrize("machine", [False, True])
@pytest.mark.parametrize("role", ["super_admin", "admin", "user", "api_user"])
def test_claim_profile_is_hidden_by_default_and_enabled_ranges_are_bounded(role, machine):
    granted = CLAIM_ACTIONS | {"profile.read"}
    assert profile_summary(uuid4(), "human", role, granted, machine=machine)["actions"] == [
        "profile.read"
    ]
    summary = profile_summary(
        uuid4(),
        "machine" if machine else "human",
        role,
        granted,
        machine=machine,
        claims_enabled=True,
    )
    expected = {"data.claim", "data.claim.read", "data.claim.payload.read", "profile.read"}
    if role == "super_admin" and not machine:
        expected.add("data.publish.manage")
    assert summary["actions"] == sorted(expected)
    assert summary["ranges"] == {
        action: ["all"] if action == "data.publish.manage" else ["self"] for action in expected
    }


def test_temporary_or_ungranted_claim_actions_are_not_created():
    assert (
        profile_summary(
            uuid4(),
            "human",
            "super_admin",
            CLAIM_ACTIONS,
            machine=False,
            temporary=True,
            claims_enabled=True,
        )["actions"]
        == []
    )
    assert profile_summary(
        uuid4(),
        "human",
        "super_admin",
        frozenset({"profile.read"}),
        machine=False,
        claims_enabled=True,
    )["actions"] == ["profile.read"]


def test_claim_switch_defaults_off_and_foundation_refuses_uncomposed_services(
    settings, monkeypatch
):
    monkeypatch.delenv("API_DATA_CLAIMS_ENABLED", raising=False)
    assert DataSettings().claims_enabled is False
    monkeypatch.setenv("API_DATA_CLAIMS_ENABLED", "true")
    with pytest.raises(DataUnavailableError):
        create_app(settings)
