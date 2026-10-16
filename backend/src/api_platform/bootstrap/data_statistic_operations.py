"""Statistics reuse the existing authentication and resource error boundaries."""

from typing import Literal

from api_platform.application.data_statistics import (
    StatisticFilter,
    StatisticKind,
    StatisticService,
    StatisticSnapshot,
)
from api_platform.application.data_types import DataActor
from api_platform.bootstrap.data_operations import ComposedDataTypeOperations, available
from api_platform.bootstrap.resources import Resources
from api_platform.infrastructure.data_statistics import SqlStatisticWork


class ComposedStatisticOperations:
    def __init__(self, resources: Resources, authenticator: ComposedDataTypeOperations) -> None:
        self._authenticator = authenticator
        self._service = StatisticService(lambda: SqlStatisticWork(resources.sessions))

    async def actor(self, bearer: str) -> DataActor:
        return await self._authenticator.actor(bearer)

    async def query(
        self, actor: DataActor, kind: StatisticKind, filters: StatisticFilter
    ) -> tuple[StatisticSnapshot, Literal["self", "all"]]:
        return await available(self._service.query(actor, kind, filters))
