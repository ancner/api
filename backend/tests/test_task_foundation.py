"""ADR-027 foundation: conservative observation, independent protection, no executable tasks."""

import base64
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import ValidationError
from test_device_presence_foundation import token_work

from api_platform.application.identity_http import profile_summary
from api_platform.application.identity_sessions import SessionUser
from api_platform.application.identity_tokens import (
    ActorReference,
    IdentityForbidden,
    TokenUser,
    issue_token,
)
from api_platform.application.task_crypto import TaskCiphertext, TaskPayloadContext
from api_platform.bootstrap import register_task_keys
from api_platform.bootstrap.app import create_app
from api_platform.bootstrap.settings import Settings
from api_platform.bootstrap.task_settings import TaskSettings
from api_platform.domain.task_rules import (
    TASK_ACTIONS,
    TASK_MACHINE_ACTIONS,
    TaskUnavailableError,
    TaskValidationError,
    encode_task_payload,
    observe_task,
    validate_task_labels,
)
from api_platform.infrastructure.data_crypto import KeyRing
from api_platform.infrastructure.data_json import JcsCanonicalizer
from api_platform.infrastructure.task_crypto import AeadTaskProtector, TaskKeyRing
from api_platform.infrastructure.token_security import CredentialTokenSecurity

NOW = datetime(2026, 10, 19, tzinfo=UTC)


def observation(**changes):
    values = dict(
        status="running",
        timeout_seconds=30,
        updated_at=NOW,
        delivered_at=NOW,
        delivery_epoch=1,
        current_epoch=1,
        device_status="active",
        review_required=False,
        checked_at=NOW,
    )
    return observe_task(**(values | changes))


@pytest.mark.parametrize(
    "changes,state,reason",
    [
        ({}, "in_progress", None),
        ({"checked_at": NOW + timedelta(seconds=29.999)}, "in_progress", None),
        ({"checked_at": NOW + timedelta(seconds=30)}, "result_unknown", "deadline_exceeded"),
        ({"review_required": True}, "result_unknown", "review_required"),
        ({"current_epoch": 2}, "result_unknown", "identity_changed"),
        ({"device_status": "disabled", "current_epoch": 2}, "result_unknown", "device_disabled"),
        (
            {"checked_at": NOW - timedelta(seconds=1), "device_status": "disabled"},
            "result_unknown",
            "clock_anomaly",
        ),
    ],
)
def test_unknown_keeps_facts_and_reason_priority(changes, state, reason):
    value = observation(**changes)
    assert (value.state, value.reason) == (state, reason)
    assert value.deadline_at == NOW + timedelta(seconds=30)
    assert value.requires_manual_review == (state == "result_unknown")


@pytest.mark.parametrize("status", ["succeeded", "failed", "reconciled"])
def test_terminal_never_reopens_or_reallocates_due_to_later_clock_or_disable(status):
    value = observation(
        status=status, device_status="disabled", current_epoch=2, checked_at=NOW + timedelta(days=2)
    )
    assert value.state == "terminal" and not value.requires_manual_review


@pytest.mark.parametrize(
    "changes",
    [
        {"timeout_seconds": True},
        {"timeout_seconds": 29},
        {"timeout_seconds": 86401},
        {"current_epoch": 0},
        {"current_epoch": True},
        {"review_required": 1},
        {"delivery_epoch": None},
        {"delivered_at": None},
        {"checked_at": NOW.replace(tzinfo=None)},
        {"updated_at": NOW.replace(tzinfo=None)},
        {"status": "offline"},
        {"status": "queued"},
        {"device_status": "online"},
    ],
)
def test_bad_facts_fail_closed(changes):
    with pytest.raises(TaskValidationError):
        observation(**changes)


@pytest.mark.parametrize("status", ["queued", "cancelled"])
def test_unassigned_states_have_no_deadline(status):
    value = observation(status=status, delivered_at=None, delivery_epoch=None)
    assert value.deadline_at is None
    assert value.state == ("queued" if status == "queued" else "terminal")


@pytest.mark.parametrize(
    "values",
    [("Abc", 1, 30), ("ok", 1, 30), ("valid", True, 30), ("valid", 0, 30), ("valid", 1, False)],
)
def test_labels_do_not_coerce_invalid_inputs(values):
    with pytest.raises(TaskValidationError):
        validate_task_labels(*values)


def context(kind="input"):
    return TaskPayloadContext(
        uuid4(),
        uuid4(),
        "unit_task",
        1,
        kind,
        None,
        uuid4() if kind == "result" else None,
        "task_a",
    )


def protector():
    return AeadTaskProtector(TaskKeyRing({"task_a": b"T" * 32}, "task_a"), JcsCanonicalizer())


@pytest.mark.parametrize("kind", ["input", "result", "reconciliation"])
def test_each_kind_roundtrip_and_no_plaintext_representations(kind):
    owner = protector()
    ctx = context(kind)
    payload = {"sensitive": "synthetic-test-value", "number": 1}
    value = owner.encrypt(payload, ctx)
    assert owner.decrypt(value, ctx) == payload
    assert b"synthetic-test-value" not in value.ciphertext
    assert "synthetic-test-value" not in repr(value)
    assert len(value.nonce) == 12


@pytest.mark.parametrize("change", ["task_id", "device_id", "task_type", "task_version", "key_id"])
def test_aad_or_key_tampering_never_crosses_context(change):
    owner = protector()
    ctx = context()
    value = owner.encrypt({}, ctx)
    replacement = (
        uuid4()
        if change.endswith("_id") and change != "key_id"
        else (2 if change == "task_version" else "other_valid")
    )
    with pytest.raises(TaskUnavailableError):
        owner.decrypt(value, replace(ctx, **{change: replacement}))


def test_input_cannot_be_reinterpreted_as_a_result_or_evidence():
    owner = protector()
    ctx = context()
    value = owner.encrypt({"v": 1}, ctx)
    for altered in [
        replace(ctx, kind="result", report_id=uuid4()),
        replace(ctx, kind="reconciliation"),
    ]:
        with pytest.raises(TaskUnavailableError):
            owner.decrypt(value, altered)
    for broken in [
        TaskCiphertext(b"short", value.ciphertext),
        TaskCiphertext(value.nonce, value.ciphertext[:-1]),
    ]:
        with pytest.raises(TaskUnavailableError):
            owner.decrypt(broken, ctx)


def test_task_material_cannot_alias_another_id_and_binding_domain_matches_existing():
    with pytest.raises(TaskUnavailableError):
        TaskKeyRing({"a": b"T" * 32, "b": b"T" * 32}, "a")
    ring = TaskKeyRing({"task_a": b"T" * 32}, "task_a")
    old = KeyRing({"data": b"T" * 32}, {"dedup": b"D" * 32}, "data", "dedup")
    assert ring.binding_digest("task_a") == old.binding_digest("encryption", "data")
    assert "TTTT" not in repr(ring)
    with pytest.raises(TypeError):
        ring.keys["b"] = b"B" * 32


def test_ciphertext_authenticates_the_frozen_task_aad_byte_protocol():
    from uuid import UUID

    ctx = TaskPayloadContext(
        UUID("00000000-0000-4000-8000-000000000002"),
        UUID("00000000-0000-4000-8000-000000000001"),
        "unit_task",
        1,
        "input",
        None,
        None,
        "task_a",
    )
    value = protector().encrypt({"z": 2, "a": 1}, ctx)
    aad = (
        b'{"device_id":"00000000-0000-4000-8000-000000000001","format":"aes256gcm-1",'
        b'"instance_id":null,"key_id":"task_a","kind":"input","purpose":"api-task-payload-v1",'
        b'"report_id":null,"task_id":"00000000-0000-4000-8000-000000000002",'
        b'"task_type":"unit_task","task_version":1}'
    )
    assert AESGCM(b"T" * 32).decrypt(value.nonce, value.ciphertext, aad) == b'{"a":1,"z":2}'


@pytest.mark.parametrize(
    "payload,kind",
    [
        ({"large": "a" * 8192}, "input"),
        ({}, "reconciliation"),
        ({"bad": float("nan")}, "input"),
        ({"bad": "\x00"}, "input"),
    ],
)
def test_payload_bounds_and_evidence_requirement(payload, kind):
    with pytest.raises(TaskValidationError):
        encode_task_payload(JcsCanonicalizer(), payload, kind)


def test_task_switch_default_and_no_unassembled_entry(settings):
    assert not settings.device_tasks_enabled
    with pytest.raises(ValidationError):
        Settings(**(settings.model_dump() | {"device_tasks_enabled": True}))
    with pytest.raises(RuntimeError, match="not assembled"):
        create_app(
            settings.model_copy(update={"device_tasks_enabled": True, "devices_enabled": True})
        )


def test_explicit_secret_mapping_and_redacted_errors():
    encoded = base64.b64encode(b"T" * 32).decode()
    config = TaskSettings(
        encryption_keys=json.dumps({"task_a": encoded}), active_encryption_key_id="task_a"
    )
    assert config.key_ring().active_id == "task_a" and encoded not in repr(config)
    for config in [
        TaskSettings(),
        TaskSettings(encryption_keys="private-invalid", active_encryption_key_id="a"),
    ]:
        with pytest.raises(TaskUnavailableError) as error:
            config.key_ring()
        assert "private-invalid" not in str(error.value)


def test_registration_cli_rejects_secret_arguments_without_printing_them(capsys):
    assert register_task_keys.main(["synthetic-private-argument"]) == 2
    assert "synthetic-private-argument" not in capsys.readouterr().err


def test_registration_cli_never_prints_private_failure_details(capsys):
    with patch.object(
        register_task_keys, "register", AsyncMock(side_effect=RuntimeError("private-detail"))
    ):
        assert register_task_keys.main([]) == 1
    output = capsys.readouterr()
    assert "private-detail" not in output.err + output.out


@pytest.mark.parametrize(
    "role,machine,bound,expected",
    [
        ("super_admin", False, False, TASK_ACTIONS),
        ("admin", False, False, frozenset()),
        ("api_user", True, True, TASK_MACHINE_ACTIONS),
        ("api_user", True, False, frozenset()),
        ("super_admin", True, True, frozenset()),
    ],
)
def test_profiles_hide_unavailable_or_unbound_actions_and_show_exact_ranges(
    role, machine, bound, expected
):
    for enabled in [False, True]:
        result = profile_summary(
            uuid4(),
            "machine" if machine else "human",
            role,
            TASK_ACTIONS | {"profile.read"},
            machine=machine,
            tasks_enabled=enabled,
            devices_enabled=True,
            device_managed=bound,
        )
        assert set(result["actions"]) & TASK_ACTIONS == (expected if enabled else frozenset())
        for code in expected if enabled else []:
            assert result["ranges"][code] == (
                ["self"]
                if machine
                else (["machine"] if code in {"task.pull", "task.execute"} else ["all"])
            )


@pytest.mark.parametrize(
    "enabled,bound,allowed", [(False, True, False), (True, False, False), (True, True, True)]
)
async def test_task_scope_issuance_requires_switch_binding_and_original_intersection(
    enabled, bound, allowed
):
    grant = TASK_MACHINE_ACTIONS | {"device.manage", "token.issue"}
    owner = TokenUser(
        SessionUser(uuid4(), "human", "active", 1, False, None), "super_admin", grant, frozenset()
    )
    target = TokenUser(
        SessionUser(uuid4(), "machine", "active", 1, False, None), "api_user", grant, grant, bound
    )
    work = token_work()
    with patch(
        "api_platform.application.identity_tokens._locked",
        AsyncMock(return_value=(owner, target, Mock(reauthenticated_at=datetime.now(UTC)))),
    ):

        async def run():
            return await issue_token(
                lambda: work,
                CredentialTokenSecurity(),
                actor=ActorReference(owner.state.id, uuid4()),
                target_id=target.state.id,
                name="task fixture",
                scopes=TASK_MACHINE_ACTIONS,
                tasks_enabled=enabled,
            )

        if allowed:
            value = await run()
            assert value.metadata.scopes == TASK_MACHINE_ACTIONS
        else:
            with pytest.raises(IdentityForbidden):
                await run()
            work.tokens.create.assert_not_awaited()


def test_deadline_is_utc_even_when_an_adapter_supplies_another_aware_offset():
    local = NOW.astimezone(timezone(timedelta(hours=8)))
    value = observation(delivered_at=local, updated_at=local)
    assert value.deadline_at.tzinfo is UTC
    assert value.deadline_at == NOW + timedelta(seconds=30)
