"""Database resources. No schema, table creation, or business repositories."""

import asyncio
from types import TracebackType
from typing import Self

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class SqlAlchemyUnitOfWork:
    """One task, one transaction. Exiting without commit always rolls back."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions
        self._session: AsyncSession | None = None
        self._owner: asyncio.Task[object] | None = None
        self._used = False
        self._committed = False

    @property
    def session(self) -> AsyncSession:
        self._check_owner()
        if self._session is None or self._committed:
            raise RuntimeError("No active transaction")
        return self._session

    def _check_owner(self) -> None:
        if self._owner is not asyncio.current_task():
            raise RuntimeError("A unit of work cannot be shared across tasks")

    async def __aenter__(self) -> Self:
        if self._used:
            raise RuntimeError("Create a new unit of work for each transaction")
        self._used = True
        self._owner = asyncio.current_task()
        session = self._sessions()
        self._session = session
        try:
            await session.begin()
        except BaseException:
            await session.close()
            self._session = None
            raise
        return self

    async def commit(self) -> None:
        session = self.session
        await session.commit()
        self._committed = True

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._check_owner()
        session = self._session
        if session is None:
            return
        try:
            if not self._committed:
                await session.rollback()
        finally:
            try:
                await session.close()
            finally:
                self._session = None
