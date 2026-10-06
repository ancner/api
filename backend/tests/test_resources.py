from unittest.mock import AsyncMock, Mock

import pytest

from api_platform.bootstrap.resources import open_resources
from api_platform.bootstrap.settings import Settings


async def test_real_resources_are_lazy_and_can_close_without_service_connections(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "asyncpg.connect", AsyncMock(side_effect=AssertionError("Unexpected DB IO"))
    )
    monkeypatch.setattr(
        "redis.asyncio.Redis.execute_command",
        AsyncMock(side_effect=AssertionError("Unexpected Redis IO")),
    )
    async with open_resources(settings) as resources:
        assert resources.unit_of_work() is not resources.unit_of_work()


async def test_resources_close_when_lifespan_body_fails(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = Mock(dispose=AsyncMock())
    redis = Mock(aclose=AsyncMock())
    monkeypatch.setattr(
        "api_platform.bootstrap.resources.create_async_engine", Mock(return_value=engine)
    )
    monkeypatch.setattr("api_platform.bootstrap.resources.Redis.from_url", Mock(return_value=redis))
    with pytest.raises(ValueError):
        async with open_resources(settings):
            raise ValueError("failure")
    redis.aclose.assert_awaited_once()
    engine.dispose.assert_awaited_once()


async def test_partial_initialization_releases_engine(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = Mock(dispose=AsyncMock())
    monkeypatch.setattr(
        "api_platform.bootstrap.resources.create_async_engine", Mock(return_value=engine)
    )
    monkeypatch.setattr(
        "api_platform.bootstrap.resources.Redis.from_url", Mock(side_effect=ValueError)
    )
    with pytest.raises(ValueError):
        async with open_resources(settings):
            pass
    engine.dispose.assert_awaited_once()
