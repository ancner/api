"""Compose settings, status, access keys and public access (ADR-042)."""

from typing import Literal
from uuid import UUID

from api_platform.application.data_access import (
    AccessKeyService,
    IssuedKey,
    PublicClaim,
    PublicService,
)
from api_platform.application.data_claims import ClaimService
from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_queries import RecordQueryService
from api_platform.application.data_record_edits import RecordEditService
from api_platform.application.data_records import RecordMetadata, RecordService
from api_platform.application.data_route_calls import CallResult, RouteCallService
from api_platform.application.data_routes import DataRoute, RouteService
from api_platform.application.data_states import (
    Order,
    StateService,
    Status,
    StatusChange,
    TypeSettings,
)
from api_platform.application.data_types import DataActor
from api_platform.application.identity_tokens import TokenMetadata
from api_platform.bootstrap.data_operations import ComposedDataTypeOperations, available
from api_platform.bootstrap.resources import Resources
from api_platform.domain.data_routes import RouteSpec
from api_platform.domain.data_rules import Json
from api_platform.infrastructure.data_access import access_work, public_work
from api_platform.infrastructure.data_claims import claim_work
from api_platform.infrastructure.data_json import JcsCanonicalizer, decode_payload
from api_platform.infrastructure.data_queries import SqlQueryWork
from api_platform.infrastructure.data_record_edits import SqlEditWork
from api_platform.infrastructure.data_records import SqlRecordWork
from api_platform.infrastructure.data_routes import route_work
from api_platform.infrastructure.data_states import state_work
from api_platform.infrastructure.public_limiter import RedisPublicLimiter
from api_platform.infrastructure.token_security import CredentialTokenSecurity
from api_platform.infrastructure.token_vault import AeadTokenVault


class ComposedStateOperations:
    def __init__(
        self,
        resources: Resources,
        authenticator: ComposedDataTypeOperations,
        *,
        claims_enabled: bool,
    ) -> None:
        if resources.data is None:
            raise DataUnavailableError()
        self._authenticator = authenticator
        self._claims_enabled = claims_enabled
        sessions = resources.sessions
        self._states = StateService(lambda: state_work(sessions))
        self._keys = AccessKeyService(
            lambda: access_work(sessions),
            CredentialTokenSecurity(),
            AeadTokenVault(resources.data.keys),
        )
        records = RecordService(lambda: SqlRecordWork(sessions), resources.data, JcsCanonicalizer())
        claims = ClaimService(lambda: claim_work(sessions), resources.data, decode_payload)
        self._public = PublicService(
            lambda: public_work(sessions), records, claims, RedisPublicLimiter(resources.redis)
        )
        self._routes = RouteService(lambda: route_work(sessions))
        self._calls = RouteCallService(
            lambda: public_work(sessions),
            self._public,
            records,
            claims,
            RecordQueryService(lambda: SqlQueryWork(sessions), resources.data, decode_payload),
            self._states,
            RecordEditService(
                lambda: SqlEditWork(sessions),
                resources.data,
                JcsCanonicalizer(),
                decode_payload,
            ),
        )

    async def actor(self, bearer: str) -> DataActor:
        return await self._authenticator.actor(bearer)

    # -- settings and status (managers)
    async def get_settings(self, actor: DataActor, type_id: UUID) -> TypeSettings:
        return await available(self._states.get_settings(actor, type_id))

    async def update_settings(
        self, actor: DataActor, type_id: UUID, changes: dict[str, object], request_id: str
    ) -> TypeSettings:
        return await available(self._states.update_settings(actor, type_id, changes, request_id))

    async def set_status(
        self, actor: DataActor, record_id: UUID, target: Status, request_id: str
    ) -> StatusChange:
        return await available(self._states.set_status(actor, record_id, target, request_id))

    # -- access keys (managers)
    async def keys(self, actor: DataActor, type_id: UUID) -> list[TokenMetadata]:
        return await available(self._keys.keys(actor, type_id))

    async def issue_key(
        self,
        actor: DataActor,
        type_id: UUID,
        name: str,
        scopes: frozenset[str],
        days: int | None,
        request_id: str,
    ) -> IssuedKey:
        return await available(self._keys.issue(actor, type_id, name, scopes, days, request_id))

    async def revoke_key(
        self, actor: DataActor, type_id: UUID, token_id: UUID, request_id: str
    ) -> None:
        await available(self._keys.revoke(actor, type_id, token_id, request_id))

    async def delete_key(
        self, actor: DataActor, type_id: UUID, token_id: UUID, request_id: str
    ) -> None:
        await available(self._keys.remove(actor, type_id, token_id, request_id))

    async def reveal_key(
        self, actor: DataActor, type_id: UUID, token_id: UUID, request_id: str
    ) -> str:
        return await available(self._keys.reveal(actor, type_id, token_id, request_id))

    # -- routes: configuration (managers) and dispatch (credential optional)
    async def route_list(self, actor: DataActor) -> list[DataRoute]:
        return await available(self._routes.list(actor))

    async def route_get(self, actor: DataActor, identifier: UUID) -> DataRoute:
        return await available(self._routes.get(actor, identifier))

    async def route_create(self, actor: DataActor, spec: RouteSpec, request_id: str) -> DataRoute:
        return await available(self._routes.create(actor, spec, request_id))

    async def route_update(
        self, actor: DataActor, identifier: UUID, expected: int, spec: RouteSpec, request_id: str
    ) -> DataRoute:
        return await available(self._routes.update(actor, identifier, expected, spec, request_id))

    async def route_delete(self, actor: DataActor, identifier: UUID, request_id: str) -> None:
        await available(self._routes.delete(actor, identifier, request_id))

    async def open_actor(self, bearer: str | None) -> DataActor | None:
        return None if bearer is None else await self._authenticator.actor(bearer)

    async def route_call(
        self,
        actor: DataActor | None,
        route: str,
        method: str,
        body: dict[str, Json],
        address: str,
        request_id: str,
    ) -> CallResult:
        if not self._claims_enabled:
            raise DataUnavailableError()
        return await available(self._calls.call(actor, route, method, body, address, request_id))

    # -- anonymous access
    async def public_submit(
        self,
        code: str,
        payload: dict[str, Json],
        submission_id: UUID | None,
        address: str,
        request_id: str,
    ) -> RecordMetadata:
        return await available(
            self._public.submit(code, payload, submission_id, address, request_id)
        )

    async def public_claim(
        self,
        code: str,
        order: Order | None,
        claim_request_id: UUID | None,
        address: str,
        request_id: str,
    ) -> PublicClaim:
        if not self._claims_enabled:
            raise DataUnavailableError()
        return await available(
            self._public.claim(code, order, claim_request_id, address, request_id)
        )

    async def public_report(
        self,
        code: str,
        claim_id: UUID,
        result: Literal["succeeded", "released"],
        address: str,
        request_id: str,
    ) -> StatusChange:
        if not self._claims_enabled:
            raise DataUnavailableError()
        return await available(self._public.report(code, claim_id, result, address, request_id))
