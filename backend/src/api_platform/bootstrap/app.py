"""Application factory. Infrastructure is assembled only within its lifespan."""

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import FastAPI

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.bootstrap.auth_operations import ComposedAuthOperations
from api_platform.bootstrap.auth_resources import open_app_resources
from api_platform.bootstrap.data_claim_operations import ComposedClaimOperations
from api_platform.bootstrap.data_operations import ComposedDataTypeOperations
from api_platform.bootstrap.data_record_operations import ComposedRecordOperations
from api_platform.bootstrap.data_settings import DataSettings
from api_platform.bootstrap.data_state_operations import ComposedStateOperations
from api_platform.bootstrap.data_statistic_operations import ComposedStatisticOperations
from api_platform.bootstrap.device_operations import ComposedDeviceOperations
from api_platform.bootstrap.device_presence_operations import ComposedPresenceOperations
from api_platform.bootstrap.resources import Resources
from api_platform.bootstrap.settings import Settings
from api_platform.bootstrap.task_operations import ComposedTaskOperations
from api_platform.domain.client_address import parse_trusted_proxies
from api_platform.infrastructure.data_json import decode_payload
from api_platform.presentation.auth import router as auth_router
from api_platform.presentation.data_claims import router as data_claims_router
from api_platform.presentation.data_open import router as data_open_router
from api_platform.presentation.data_records import router as data_records_router
from api_platform.presentation.data_routes import router as data_routes_router
from api_platform.presentation.data_states import public_router as data_public_router
from api_platform.presentation.data_states import records_router as data_status_router
from api_platform.presentation.data_states import types_router as data_settings_router
from api_platform.presentation.data_statistics import claims_router as claim_statistics_router
from api_platform.presentation.data_statistics import records_router as record_statistics_router
from api_platform.presentation.data_types import router as data_types_router
from api_platform.presentation.device_presence import router as presence_router
from api_platform.presentation.device_tasks import router as tasks_router
from api_platform.presentation.devices import router as devices_router
from api_platform.presentation.http import RequestContextMiddleware, register_error_handlers
from api_platform.presentation.identity import router as identity_router
from api_platform.presentation.management import router as management_router
from api_platform.presentation.users import router as users_router

ResourceFactory = Callable[[Settings], AbstractAsyncContextManager[Resources]]
logger = logging.getLogger("api_platform.lifecycle")


def create_app(
    settings: Settings | None = None, *, resource_factory: ResourceFactory = open_app_resources
) -> FastAPI:
    config = settings if settings is not None else Settings()
    if config.device_presence_enabled and not config.devices_enabled:
        raise RuntimeError("Device presence requires device management")
    if config.device_tasks_enabled and not config.devices_enabled:
        raise RuntimeError("Device tasks require device management")
    data_config = DataSettings()
    if data_config.claims_enabled and not data_config.enabled:
        raise DataUnavailableError()
    trusted_proxies = parse_trusted_proxies(config.trusted_proxies)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with resource_factory(config) as resources:
            app.state.resources = resources
            app.state.trusted_proxies = trusted_proxies
            app.state.authentication = (
                ComposedAuthOperations(
                    resources,
                    publications_enabled=data_config.claims_enabled,
                    claims_enabled=data_config.claims_enabled,
                    devices_enabled=config.devices_enabled,
                    presence_enabled=config.device_presence_enabled,
                    tasks_enabled=config.device_tasks_enabled,
                )
                if getattr(resources, "identity", None)
                else None
            )
            if config.devices_enabled and app.state.authentication is None:
                raise RuntimeError("Device management requires identity resources")
            app.state.devices = (
                ComposedDeviceOperations(resources, app.state.authentication)
                if config.devices_enabled
                else None
            )
            app.state.device_tasks = (
                ComposedTaskOperations(resources, app.state.authentication)
                if config.device_tasks_enabled
                else None
            )
            app.state.device_presence = (
                ComposedPresenceOperations(resources, app.state.authentication, config)
                if config.device_presence_enabled
                else None
            )
            app.state.data_types = (
                ComposedDataTypeOperations(resources)
                if getattr(resources, "data", None) and getattr(resources, "identity", None)
                else None
            )
            app.state.data_records = (
                ComposedRecordOperations(resources, app.state.data_types)
                if app.state.data_types is not None
                else None
            )
            app.state.data_decoder = decode_payload
            app.state.data_statistics = (
                ComposedStatisticOperations(resources, app.state.data_types)
                if data_config.enabled and app.state.data_types is not None
                else None
            )
            app.state.data_states = (
                ComposedStateOperations(
                    resources, app.state.data_types, claims_enabled=data_config.claims_enabled
                )
                if data_config.enabled and app.state.data_types is not None
                else None
            )
            app.state.data_claims = (
                ComposedClaimOperations(resources, app.state.data_types)
                if data_config.claims_enabled
                else None
            )
            logger.info("application_started", extra={"event": "application_started"})
            try:
                yield
            finally:
                del app.state.device_tasks
                del app.state.device_presence
                del app.state.devices
                del app.state.resources
                del app.state.authentication
                del app.state.data_types
                del app.state.data_records
                del app.state.data_decoder
                del app.state.data_statistics
                del app.state.data_states
                del app.state.data_claims
                logger.info("application_stopped", extra={"event": "application_stopped"})

    app = FastAPI(title="API", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)
    app.include_router(auth_router)
    app.include_router(identity_router)
    app.include_router(users_router)
    app.include_router(management_router)
    if config.devices_enabled:
        app.include_router(devices_router)
    if config.device_presence_enabled:
        app.include_router(presence_router)
    if config.device_tasks_enabled:
        app.include_router(tasks_router)
    if data_config.enabled:
        app.include_router(data_types_router)
        app.include_router(data_records_router)
        app.include_router(record_statistics_router)
        app.include_router(data_settings_router)
        app.include_router(data_status_router)
        app.include_router(data_public_router)
        app.include_router(data_routes_router)
        if data_config.claims_enabled:
            app.include_router(data_claims_router)
            app.include_router(claim_statistics_router)
        app.include_router(data_open_router)  # catch-all `/{route}/{method}`: always last
    return app
