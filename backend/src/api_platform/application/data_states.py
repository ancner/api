"""ADR-042: record status, per-model claim rules and model-level access (no storage imports)."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from api_platform.application.data_types import DataActor, DataIdentityRepository, authorize
from api_platform.application.identity_tokens import IdentityForbidden, IdentityNotFound
from api_platform.application.transactions import UnitOfWork
from api_platform.domain.data_limits import parse_rules, valid_open_fields
from api_platform.domain.data_routes import closable_methods, group_of, settable_methods
from api_platform.domain.data_rules import DataValidationError

Status = Literal["unused", "used", "disabled", "succeeded"]
Order = Literal["fifo", "lifo", "random"]
Access = Literal["members", "key", "public"]
MethodAccess = Literal["members", "key", "public", "closed"]
STATUSES: tuple[Status, ...] = ("unused", "used", "disabled", "succeeded")
ORDERS: tuple[Order, ...] = ("fifo", "lifo", "random")
ACCESS: tuple[Access, ...] = ("members", "key", "public")
METHOD_ACCESS: tuple[MethodAccess, ...] = ("members", "key", "public", "closed")
# Scopes a model access key may carry (all are machine-allowed, none can manage anything).
KEY_SCOPES = frozenset(
    {
        "data.submit",
        "data.claim",
        "data.claim.read",
        "data.claim.payload.read",
        "data.read",
        "data.payload.read",
    }
)


class StateConflict(ValueError):
    """The record is not in a state this transition may start from."""


@dataclass(frozen=True)
class TypeSettings:
    type_id: UUID
    allow_repeat_claim: bool = False
    default_order: Order = "fifo"
    # None = inherit the route's setting (ADR-047).
    submit_access: Access | None = None
    claim_access: Access | None = None
    public_rate_limit: int | None = None
    public_user_id: UUID | None = None
    updated_at: datetime | None = None
    # Read-only copies of the owning route's access, never persisted with the model.
    inherited_submit: Access = "members"
    inherited_claim: Access = "members"
    inherited_read: Access = "members"
    inherited_edit: Access = "members"
    # Per-method choices of this model, and the methods of its route (read-only copy).
    method_access: dict[str, MethodAccess] = field(default_factory=dict)
    route_methods: tuple[str, ...] = ()
    inherited_rate_limit: int | None = None
    # Open request fields and the limit rules built on them (ADR-048).
    open_fields: list[str] = field(default_factory=list)
    rate_rules: list[dict[str, object]] = field(default_factory=list)

    @property
    def effective_submit(self) -> Access:
        return self.submit_access or self.inherited_submit

    @property
    def effective_claim(self) -> Access:
        return self.claim_access or self.inherited_claim

    @property
    def effective_rate_limit(self) -> int | None:
        return self.public_rate_limit or self.inherited_rate_limit

    def validate(self) -> None:
        if (
            type(self.allow_repeat_claim) is not bool
            or self.default_order not in ORDERS
            or (self.submit_access is not None and self.submit_access not in ACCESS)
            or (self.claim_access is not None and self.claim_access not in ACCESS)
            or not valid_open_fields(self.open_fields)
            or parse_rules(self.rate_rules, self.open_fields) is None
            or not isinstance(self.method_access, dict)
            or any(not method_mode_ok(name, mode) for name, mode in self.method_access.items())
            or (
                self.public_rate_limit is not None
                and (
                    type(self.public_rate_limit) is not int
                    or not 1 <= self.public_rate_limit <= 100000
                )
            )
        ):
            raise DataValidationError()


def method_mode_ok(name: str, mode: object) -> bool:
    """Methods open to non-managers take any mode; managers-only ones can only be closed."""
    if name in settable_methods():
        return mode in METHOD_ACCESS
    return name in closable_methods() and mode == "closed"


def effective_access(settings: TypeSettings, method: str) -> MethodAccess:
    """Who may call one method: the model's own choice ("closed" means nobody), else its
    older group setting, else the route's default for that kind of method."""
    chosen = settings.method_access.get(method)
    if chosen is not None:
        return chosen
    group = group_of(method)
    if group == "submit":
        return settings.effective_submit
    if group == "claim":
        return settings.effective_claim
    if group == "edit":
        return settings.inherited_edit
    return settings.inherited_read


@dataclass(frozen=True)
class AccessContext:
    """How the calling principal relates to one model."""

    settings: TypeSettings
    bound_type_id: UUID | None = None  # set when the caller is a model access key
    guest: bool = False  # principal exists only for access keys / public access


def member_context(type_id: UUID) -> AccessContext:
    return AccessContext(TypeSettings(type_id))


def ensure_open(settings: TypeSettings, method: str) -> None:
    """The older submit/claim/result calls honour a method switched off for the model too."""
    if settings.method_access.get(method) == "closed":
        raise IdentityNotFound()


def check_access(
    context: AccessContext,
    actor: DataActor,
    type_id: UUID,
    kind: Literal["submit", "claim", "read", "edit"],
) -> None:
    """Model-level gate on top of the global permission check.

    Members (ordinary accounts and tokens) keep working in every mode. Key holders need a key
    bound to this model and a mode that admits keys; anonymous callers need the public mode.
    A guest principal that is not an exact match is always refused.
    """
    settings = context.settings
    mode = (
        settings.effective_submit
        if kind == "submit"
        else settings.effective_claim
        if kind == "claim"
        else settings.inherited_edit
        if kind == "edit"
        else settings.inherited_read
    )
    if actor.forced_mode is not None:
        mode = actor.forced_mode  # type: ignore[assignment]
    if actor.public:
        if mode != "public" or not context.guest:
            raise IdentityForbidden()
        return
    if context.bound_type_id is not None:
        if context.bound_type_id != type_id or mode not in {"key", "public"}:
            raise IdentityForbidden()
        return
    if context.guest:
        raise IdentityForbidden()


@dataclass(frozen=True)
class StatusChange:
    record_id: UUID
    type_id: UUID
    previous: Status
    current: Status


class StateRepository(DataIdentityRepository, Protocol):
    async def type_exists(self, type_id: UUID) -> bool: ...
    async def settings(self, type_id: UUID, *, lock: bool = False) -> TypeSettings: ...
    async def save_settings(self, value: TypeSettings) -> None: ...
    async def set_status(
        self,
        record_id: UUID,
        target: Status,
        allowed_from: frozenset[Status] | None,
        actor_id: UUID,
        now: datetime,
        subject: UUID | None,
    ) -> StatusChange | None: ...
    async def audit(
        self, actor: DataActor, action: str, target: UUID, details: dict[str, str], request_id: str
    ) -> None: ...


class StateWork(UnitOfWork, Protocol):
    @property
    def states(self) -> StateRepository: ...


StateFactory = Callable[[], AbstractAsyncContextManager[StateWork]]


class StateService:
    def __init__(self, factory: StateFactory) -> None:
        self._factory = factory

    async def get_settings(self, actor: DataActor, type_id: UUID) -> TypeSettings:
        async with self._factory() as work:
            await authorize(work.states, actor, action="data.type.read")
            if not await work.states.type_exists(type_id):
                raise IdentityNotFound()
            return await work.states.settings(type_id)

    async def update_settings(
        self, actor: DataActor, type_id: UUID, changes: dict[str, object], request_id: str
    ) -> TypeSettings:
        async with self._factory() as work:
            await authorize(work.states, actor, action="data.type.manage")
            if not await work.states.type_exists(type_id):
                raise IdentityNotFound()
            current = await work.states.settings(type_id, lock=True)
            allowed = {
                "allow_repeat_claim",
                "default_order",
                "submit_access",
                "claim_access",
                "public_rate_limit",
                "method_access",
                "open_fields",
                "rate_rules",
            }
            if not changes or not set(changes) <= allowed:
                raise DataValidationError()
            value = replace(current, **changes, updated_at=datetime.now(UTC))  # type: ignore[arg-type]
            value.validate()
            await work.states.save_settings(value)
            await work.states.audit(actor, "data.settings.update", type_id, {}, request_id)
            await authorize(work.states, actor, action="data.type.manage")
            await work.commit()
            return value

    async def set_status(
        self, actor: DataActor, record_id: UUID, target: Status, request_id: str
    ) -> StatusChange:
        """Administrator override: any state to any other state (managers only)."""
        if target not in STATUSES:
            raise DataValidationError()
        async with self._factory() as work:
            await authorize(work.states, actor, action="data.publish.manage")
            change = await work.states.set_status(
                record_id, target, None, actor.user_id, datetime.now(UTC), None
            )
            if change is None:
                raise IdentityNotFound()
            await work.states.audit(
                actor,
                "data.record.status",
                record_id,
                {"from": change.previous, "to": change.current},
                request_id,
            )
            await authorize(work.states, actor, action="data.publish.manage")
            await work.commit()
            return change
