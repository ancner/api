import asyncio
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api_platform.infrastructure.database import SqlAlchemyUnitOfWork


def make_work() -> tuple[SqlAlchemyUnitOfWork, AsyncMock]:
    session = AsyncMock(spec=AsyncSession)
    # begin() returns an awaitable transaction rather than being an async method.
    session.begin = AsyncMock()
    factory = cast(async_sessionmaker[AsyncSession], Mock(return_value=session))
    return SqlAlchemyUnitOfWork(factory), session


async def test_success_without_explicit_commit_rolls_back() -> None:
    work, session = make_work()
    async with work:
        assert work.session is session
    session.rollback.assert_awaited_once()
    session.commit.assert_not_awaited()
    session.close.assert_awaited_once()


async def test_explicit_commit_completes_before_context_exit() -> None:
    work, session = make_work()
    async with work:
        await work.commit()
        session.commit.assert_awaited_once()
        with pytest.raises(RuntimeError, match="No active transaction"):
            _ = work.session
    session.rollback.assert_not_awaited()
    session.close.assert_awaited_once()


@pytest.mark.parametrize("failure", [ValueError("failure"), asyncio.CancelledError()])
async def test_exception_and_cancellation_roll_back_and_close(failure: BaseException) -> None:
    work, session = make_work()
    with pytest.raises(type(failure)):
        async with work:
            raise failure
    session.rollback.assert_awaited_once()
    session.close.assert_awaited_once()


async def test_commit_failure_does_not_become_success() -> None:
    work, session = make_work()
    session.commit.side_effect = RuntimeError("commit failed")
    with pytest.raises(RuntimeError, match="commit failed"):
        async with work:
            await work.commit()
    session.rollback.assert_awaited_once()
    session.close.assert_awaited_once()


async def test_rollback_failure_still_closes_session() -> None:
    work, session = make_work()
    session.rollback.side_effect = RuntimeError("rollback failed")
    with pytest.raises(RuntimeError, match="rollback failed"):
        async with work:
            pass
    session.close.assert_awaited_once()


async def test_begin_failure_closes_session() -> None:
    work, session = make_work()
    session.begin.side_effect = RuntimeError("begin failed")
    with pytest.raises(RuntimeError, match="begin failed"):
        async with work:
            pass
    session.close.assert_awaited_once()


async def test_work_cannot_be_reused_or_shared_between_tasks() -> None:
    work, _ = make_work()
    async with work:
        with pytest.raises(RuntimeError, match="shared across tasks"):
            await asyncio.create_task(work.commit())
    with pytest.raises(RuntimeError, match="new unit of work"):
        async with work:
            pass


async def test_real_sqlalchemy_session_transaction_state_without_database_io() -> None:
    factory = async_sessionmaker(expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as work:
        session = work.session
        assert session.in_transaction()
    assert not session.in_transaction()
    async with SqlAlchemyUnitOfWork(factory) as work:
        assert work.session is not session
        await work.commit()


async def test_actual_task_cancellation_releases_real_session_without_database_io() -> None:
    factory = async_sessionmaker(expire_on_commit=False)
    entered = asyncio.Event()
    observed: list[AsyncSession] = []

    async def operation() -> None:
        async with SqlAlchemyUnitOfWork(factory) as work:
            observed.append(work.session)
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(operation())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not observed[0].in_transaction()
