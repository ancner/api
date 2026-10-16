"""Only known aborted SQLSTATEs and one named constraint cross the storage port."""

from contextlib import asynccontextmanager
from unittest.mock import Mock, patch

import pytest
from sqlalchemy.exc import DBAPIError, IntegrityError

from api_platform.application.data_claims import ClaimRequestRace, ClaimTransactionAborted
from api_platform.infrastructure.data_claims import claim_work


class DriverFailure(Exception):
    pass


@pytest.mark.parametrize(
    "state,constraint,expected",
    [
        ("40P01", None, ClaimTransactionAborted),
        ("40001", None, ClaimTransactionAborted),
        ("23505", "uq_data_claim_requests_subject_request", ClaimRequestRace),
        ("23505", "uq_data_claim_requests_record", IntegrityError),
        ("23503", None, DBAPIError),
        ("55P03", None, DBAPIError),
        ("57014", None, DBAPIError),
        ("08006", None, DBAPIError),
    ],
)
async def test_classification_happens_after_unit_cleanup(state, constraint, expected):
    original, native = DriverFailure(), DriverFailure()
    original.sqlstate = state
    native.constraint_name = constraint
    original.__cause__ = native
    error_type = IntegrityError if state == "23505" else DBAPIError
    error = error_type(None, None, original)
    closed = False

    @asynccontextmanager
    async def factory(_):
        nonlocal closed
        try:
            yield Mock()
        finally:
            closed = True

    with patch("api_platform.infrastructure.data_claims.SqlClaimWork", factory):
        with pytest.raises(expected):
            async with claim_work(Mock()):
                raise error
    assert closed


async def test_failed_cleanup_is_not_misclassified_as_safe_retry():
    original = DriverFailure()
    original.sqlstate = "40P01"

    @asynccontextmanager
    async def factory(_):
        try:
            yield Mock()
        finally:
            raise OSError("fixture cleanup failed")

    with patch("api_platform.infrastructure.data_claims.SqlClaimWork", factory):
        with pytest.raises(OSError):
            async with claim_work(Mock()):
                raise DBAPIError(None, None, original)
