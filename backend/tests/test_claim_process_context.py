"""The crash worker never accepts public or caller-chosen non-test schemas."""

from uuid import uuid4

import pytest
from _claim_process_worker import validate_context


def context():
    return dict(
        schema="test_identity_" + uuid4().hex,
        user_id=str(uuid4()),
        credential_id=str(uuid4()),
        type_id=str(uuid4()),
        request_id=str(uuid4()),
        phase="before_commit",
    )


@pytest.mark.parametrize(
    "change",
    [
        {"schema": "public"},
        {"schema": "test_identity_"},
        {"phase": "other"},
        {"extra": "not-allowed"},
        {"type_id": "bad"},
    ],
)
def test_crash_worker_rejects_unscoped_or_malformed_context(change):
    with pytest.raises(ValueError):
        validate_context(context() | change)


def test_crash_worker_accepts_only_explicit_test_context():
    value = context()
    assert validate_context(value) == value
