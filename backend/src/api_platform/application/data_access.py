"""Model access keys (guest credentials) and anonymous public access (ADR-042)."""

import hashlib
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol
from uuid import UUID, uuid4

from api_platform.application.data_claims import ClaimResult, ClaimService
from api_platform.application.data_records import RecordMetadata, RecordService
from api_platform.application.data_routes import DataRoute
from api_platform.application.data_states import (
    KEY_SCOPES,
    AccessContext,
    Order,
    StatusChange,
    TypeSettings,
)
from api_platform.application.data_types import DataActor, DataIdentityRepository, authorize
from api_platform.application.identity_tokens import (
    IdentityNotFound,
    SealedToken,
    StoredToken,
    TokenMetadata,
    TokenSecurity,
    TokenVault,
)
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.data_limits import MAX_VALUE_LENGTH, applicable, counter_key, parse_rules
from api_platform.domain.data_rules import DataValidationError, Json

NEVER_DAYS = 36500  # "no expiry" keys last a century; clients treat >= year 2100 as unlimited


@dataclass(frozen=True)
class IssuedKey:
    metadata: TokenMetadata
    token: str = field(repr=False)


class AccessKeyRepository(DataIdentityRepository, Protocol):
    async def type_exists(self, type_id: UUID) -> bool: ...
    async def create_key(
        self, type_id: UUID, user_id: UUID, username: str, display_name: str, token: StoredToken
    ) -> None: ...
    async def keys(self, type_id: UUID) -> list[TokenMetadata]: ...
    async def key(self, type_id: UUID, token_id: UUID) -> StoredToken | None: ...
    async def revoke(self, token_id: UUID, now: datetime) -> None: ...
    async def unbind(self, token_id: UUID) -> None: ...
    async def audit(
        self, actor: DataActor, action: str, target: UUID, details: dict[str, str], request_id: str
    ) -> None: ...


class AccessWork(UnitOfWork, Protocol):
    @property
    def keys(self) -> AccessKeyRepository: ...


AccessFactory = Callable[[], AbstractAsyncContextManager[AccessWork]]


class AccessKeyService:
    """Managers issue, list, revoke and read back keys. A key is an API token of its own
    machine principal, bound to exactly one model."""

    def __init__(
        self, factory: AccessFactory, security: TokenSecurity, vault: TokenVault | None
    ) -> None:
        self._factory, self._security, self._vault = factory, security, vault

    async def keys(self, actor: DataActor, type_id: UUID) -> list[TokenMetadata]:
        async with self._factory() as work:
            await authorize(work.keys, actor, action="data.type.manage")
            if not await work.keys.type_exists(type_id):
                raise IdentityNotFound()
            return await work.keys.keys(type_id)

    async def issue(
        self,
        actor: DataActor,
        type_id: UUID,
        name: str,
        scopes: frozenset[str],
        days: int | None,
        request_id: str,
    ) -> IssuedKey:
        # ``days=None`` means the key never expires (stored as a far-future instant).
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 100
            or (days is not None and (type(days) is not int or not 1 <= days <= 3650))
            or not scopes
            or not scopes <= KEY_SCOPES
        ):
            raise DataValidationError()
        async with self._factory() as work:
            await authorize(work.keys, actor, action="data.type.manage")
            if not await work.keys.type_exists(type_id):
                raise IdentityNotFound()
            secret = self._security.new()
            user_id, now = uuid4(), datetime.now(UTC)
            # Claiming always returns the content, so the payload scope is implied by claiming.
            if "data.claim" in scopes:
                scopes = scopes | {"data.claim.payload.read"}
            metadata = TokenMetadata(
                secret.id,
                user_id,
                name,
                now,
                now + timedelta(days=days if days is not None else NEVER_DAYS),
                actor.user_id,
                None,
                scopes,
                self._vault is not None,
            )
            sealed: SealedToken | None = (
                self._vault.seal(secret.id, secret.value) if self._vault is not None else None
            )
            await work.keys.create_key(
                type_id,
                user_id,
                f"guest-{secret.id.hex[:12]}",
                f"游客：{name}"[:100],
                StoredToken(metadata, secret.digest, sealed),
            )
            await work.keys.audit(actor, "data.access_key.issue", secret.id, {}, request_id)
            await authorize(work.keys, actor, action="data.type.manage")
            await work.commit()
        return IssuedKey(metadata, secret.value)

    async def revoke(
        self, actor: DataActor, type_id: UUID, token_id: UUID, request_id: str
    ) -> None:
        async with self._factory() as work:
            await authorize(work.keys, actor, action="data.type.manage")
            token = await work.keys.key(type_id, token_id)
            if token is None:
                raise IdentityNotFound()
            if token.metadata.revoked_at is None:
                await work.keys.revoke(token_id, datetime.now(UTC))
                await work.keys.audit(actor, "data.access_key.revoke", token_id, {}, request_id)
            await authorize(work.keys, actor, action="data.type.manage")
            await work.commit()

    async def remove(
        self, actor: DataActor, type_id: UUID, token_id: UUID, request_id: str
    ) -> None:
        """Delete a key: revoke it if still live, then drop it from the model's key list."""
        async with self._factory() as work:
            await authorize(work.keys, actor, action="data.type.manage")
            token = await work.keys.key(type_id, token_id)
            if token is None:
                raise IdentityNotFound()
            if token.metadata.revoked_at is None:
                await work.keys.revoke(token_id, datetime.now(UTC))
            await work.keys.unbind(token_id)
            await work.keys.audit(actor, "data.access_key.delete", token_id, {}, request_id)
            await authorize(work.keys, actor, action="data.type.manage")
            await work.commit()

    async def reveal(self, actor: DataActor, type_id: UUID, token_id: UUID, request_id: str) -> str:
        async with self._factory() as work:
            await authorize(work.keys, actor, action="data.type.manage")
            token = await work.keys.key(type_id, token_id)
            now = datetime.now(UTC)
            if (
                self._vault is None
                or token is None
                or token.sealed is None
                or token.metadata.revoked_at is not None
                or token.metadata.expires_at <= now
            ):
                raise IdentityNotFound()
            value = self._vault.unseal(token_id, token.sealed)
            if value is None:
                raise IdentityNotFound()
            await work.keys.audit(actor, "data.access_key.reveal", token_id, {}, request_id)
            await work.commit()
            return value


class PublicRepository(Protocol):
    async def type_by_code(self, code: str) -> UUID | None: ...
    async def settings(self, type_id: UUID, *, lock: bool = False) -> TypeSettings: ...
    async def ensure_public_user(self, type_id: UUID, code: str) -> UUID: ...
    async def access(self, actor: DataActor, type_id: UUID) -> AccessContext: ...
    async def route(self, code: str) -> DataRoute | None: ...
    async def model_in_route(self, route_id: UUID, model: str) -> UUID | None: ...
    async def record_id(self, type_id: UUID, seq: int) -> UUID | None: ...
    async def state_counts(self, type_id: UUID) -> dict[str, int]: ...
    async def release_expired(self, type_id: UUID, cutoff: datetime, now: datetime) -> int: ...
    async def model_info(self, type_id: UUID) -> dict[str, object]: ...
    async def route_models(self, route_id: UUID) -> list[dict[str, object]]: ...
    async def record_seq(self, record_id: UUID) -> int | None: ...
    async def claim_for(self, type_id: UUID, seq: int, subject: UUID) -> UUID | None: ...


class PublicWork(UnitOfWork, Protocol):
    @property
    def public(self) -> PublicRepository: ...


PublicFactory = Callable[[], AbstractAsyncContextManager[PublicWork]]


class PublicLimiter(Protocol):
    """Raises AuthenticationRateLimited when the caller exceeds the model's limit."""

    async def check(self, key: str, limit: int, window: int = 60) -> None: ...


@dataclass(frozen=True)
class PublicClaim:
    claim: ClaimResult
    payload: dict[str, Json] | None


class PublicService:
    """Anonymous submit/claim/report for models that opted into the public access mode.

    Every call acts as the model's dedicated public principal; the normal record and claim
    services still enforce model access, validation and the claim algorithm."""

    def __init__(
        self,
        factory: PublicFactory,
        records: RecordService,
        claims: ClaimService,
        limiter: PublicLimiter,
    ) -> None:
        self._factory, self._records, self._claims, self._limiter = (
            factory,
            records,
            claims,
            limiter,
        )

    async def check_rules(
        self,
        type_id: UUID,
        settings: TypeSettings,
        method: str,
        body: dict[str, Json],
        address: str,
        guest: bool,
    ) -> None:
        """Count this call against every rule of the model that applies to it (ADR-048).

        A rule needing an open field the request lacks (or carries as something other than a
        short string) is a validation error, not a shared bucket. Counting stops at the first
        rule over its limit."""
        rules = parse_rules(settings.rate_rules, settings.open_fields) or []
        due = applicable(rules, method, guest)
        needed = {name for _, rule in due for name in rule.by if name != "ip"}
        values: dict[str, str] = {}
        for name in needed:
            value = body.get(name)
            if not isinstance(value, str) or not 1 <= len(value) <= MAX_VALUE_LENGTH:
                raise DataValidationError()
            values[name] = value
        for index, rule in due:
            await self._limiter.check(
                counter_key(type_id, index, rule, address, values), rule.limit, rule.window
            )

    async def principal(
        self,
        code: str,
        kind: Literal["submit", "claim", "read", "edit"],
        address: str,
        mode: str | None = None,
    ) -> tuple[UUID, DataActor]:
        async with self._factory() as work:
            type_id = await work.public.type_by_code(code)
            if type_id is None:
                raise IdentityNotFound()
            settings = await work.public.settings(type_id)
        mode = mode or (
            settings.effective_submit
            if kind == "submit"
            else settings.effective_claim
            if kind == "claim"
            else settings.inherited_edit
            if kind == "edit"
            else settings.inherited_read
        )
        if mode != "public":
            raise IdentityNotFound()  # indistinguishable from an unknown model
        # Once the model has limit rules they replace the single per-address allowance.
        limit = None if settings.rate_rules else settings.effective_rate_limit
        if limit is not None:
            digest = hashlib.sha256(f"{type_id}|{address}".encode()).hexdigest()
            await self._limiter.check(f"api:public:{digest}", limit)
        async with self._factory() as work:
            user_id = await work.public.ensure_public_user(type_id, code)
            await work.commit()
        return type_id, DataActor(user_id, user_id, public=True, forced_mode=mode)

    async def submit(
        self,
        code: str,
        payload: dict[str, Json],
        submission_id: UUID | None,
        address: str,
        request_id: str,
    ) -> RecordMetadata:
        type_id, actor = await self.principal(code, "submit", address)
        return await self._records.submit(
            actor, type_id, submission_id or uuid4(), payload, request_id
        )

    async def claim(
        self,
        code: str,
        order: Order | None,
        claim_request_id: UUID | None,
        address: str,
        request_id: str,
    ) -> PublicClaim:
        type_id, actor = await self.principal(code, "claim", address)
        result, _ = await self._claims.allocate(
            actor, type_id, claim_request_id or uuid4(), request_id, order
        )
        payload = (
            await self._claims.payload(actor, result.id, request_id)
            if result.outcome == "allocated"
            else None
        )
        return PublicClaim(result, payload)

    async def report(
        self,
        code: str,
        claim_id: UUID,
        result: Literal["succeeded", "released"],
        address: str,
        request_id: str,
    ) -> StatusChange:
        _, actor = await self.principal(code, "claim", address)
        return await self._claims.report(actor, claim_id, result, request_id)
