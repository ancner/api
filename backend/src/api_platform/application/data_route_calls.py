"""Dispatch ``/api/v1/{route}/{method}`` calls to the underlying services (ADR-047 R1).

The route says which methods exist and who may call each group; the model is chosen by the
``model`` parameter. Every method reuses the normal record, query, claim and state services,
so validation, encryption, audit and the claim algorithm are the same as everywhere else.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from api_platform.application.data_access import PublicFactory, PublicService
from api_platform.application.data_claims import ClaimService
from api_platform.application.data_queries import RecordFilter, RecordQueryService
from api_platform.application.data_record_edits import RecordEditService
from api_platform.application.data_records import DataConflict, RecordMetadata, RecordService
from api_platform.application.data_routes import DataRoute
from api_platform.application.data_states import (
    STATUSES,
    StateConflict,
    StateService,
    Status,
    TypeSettings,
    check_access,
    effective_access,
)
from api_platform.application.data_types import DataActor
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import IdentityForbidden, IdentityNotFound
from api_platform.domain.data_routes import ALIASES, CATALOG, RESERVED_FIELDS, group_of
from api_platform.domain.data_rules import DataValidationError, Json

MAX_BATCH = 100
Kind = Literal["submit", "claim", "read", "edit"]
MAX_IMPORT = 200
# Methods that read or hand out claimed records first return the claims whose lease ran out.
LEASE_SWEEPS = frozenset({"claim", "list", "count", "get", "stateStats", "search", "export"})
ORDERS = ("fifo", "lifo", "random")


@dataclass(frozen=True)
class CallResult:
    status: int
    body: dict[str, object]


@dataclass(frozen=True)
class Call:
    actor: DataActor | None
    route: DataRoute
    type_id: UUID
    model: str
    body: dict[str, Json]
    address: str
    request_id: str


Handler = Callable[["RouteCallService", Call], Awaitable[CallResult]]


def _integer(value: object, low: int = 1, high: int = 2**53) -> int:
    if type(value) is not int or not low <= value <= high:
        raise DataValidationError()
    return value


def _search(body: dict[str, Json]) -> str | None:
    value = body.get("q")
    if value is None:
        return None
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 100:
        raise DataValidationError()
    return value.strip()


def _text(value: object, maximum: int = 64) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= maximum or not value.isascii():
        raise DataValidationError()
    return value


def _object(value: object) -> dict[str, Json]:
    if not isinstance(value, dict):
        raise DataValidationError()
    return value


def _instant(value: object) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(_text(value, 40))
    except ValueError:
        raise DataValidationError() from None
    if parsed.tzinfo is None:
        raise DataValidationError()
    return parsed


def _state(value: object) -> Status:
    if value not in STATUSES:
        raise DataValidationError()
    return value


def _route_state(call: "Call", value: object) -> Status:
    """A state code as this route names it, turned into the stored state."""
    base = call.route.spec.base_state(value)
    if base is None:
        raise DataValidationError()
    return _state(base)


def _ok(**extra: object) -> CallResult:
    return CallResult(200, {"code": 200, "message": "success", **extra})


def row(
    meta: RecordMetadata,
    has_status: bool,
    fields: dict[str, Json] | None = None,
    editable: bool = False,
    names: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """One record as a flat object: reserved fields and the user's fields side by side."""
    base: dict[str, Any] = {"id": meta.seq}
    if has_status:
        base["status"] = names[meta.status]["code"] if names else meta.status
    base["created_at"] = meta.created_at.isoformat()
    if editable:
        base["updated_at"] = (meta.updated_at or meta.created_at).isoformat()
        base["version"] = meta.version
    for key, value in (fields if fields is not None else meta.projection).items():
        if key not in RESERVED_FIELDS:
            base[key] = value
    return base


class RouteCallService:
    def __init__(
        self,
        factory: PublicFactory,
        public: PublicService,
        records: RecordService,
        claims: ClaimService,
        queries: RecordQueryService,
        states: StateService,
        edits: RecordEditService,
    ) -> None:
        self._factory, self._public, self._records = factory, public, records
        self._claims, self._queries, self._states = claims, queries, states
        self._edits = edits

    # -------------------------------------------------------------- dispatch
    async def call(
        self,
        actor: DataActor | None,
        route_code: str,
        method: str,
        body: dict[str, Json],
        address: str,
        request_id: str,
    ) -> CallResult:
        async with self._factory() as work:
            route = await work.public.route(route_code)
        if route is None:
            raise IdentityNotFound()
        name = ALIASES.get(method, method) if ALIASES.get(method) in route.spec.methods else method
        if name not in CATALOG or name not in route.spec.methods:
            raise IdentityNotFound()  # an unbound method does not exist on this route
        if name == "schema" and "model" not in body:
            if actor is None:  # the model list is not public information
                raise AuthenticationFailed()
            return await self._route_schema(route)
        model = _text(body.get("model"))
        async with self._factory() as work:
            type_id = await work.public.model_in_route(route.id, model)
        if type_id is None:
            raise IdentityNotFound()
        call = Call(actor, route, type_id, model, body, address, request_id)
        async with self._factory() as work:
            settings = await work.public.settings(type_id)
        mode = effective_access(settings, name)
        if mode == "closed":
            raise IdentityNotFound()  # switched off for this model: nobody may call it
        if settings.rate_rules:
            await self._limit(call, name, settings, mode)
        if route.spec.lease_seconds and name in LEASE_SWEEPS:
            await self._release_expired(call)
        return await HANDLERS[name](self, call)

    async def _limit(self, call: Call, method: str, settings: TypeSettings, mode: str) -> None:
        """Apply the model's limit rules to guests (public callers and access-key holders)."""
        if call.actor is None:
            if mode != "public":
                return  # turned away as unknown further on; nothing to count
            guest = True
        else:
            async with self._factory() as work:
                context = await work.public.access(call.actor, call.type_id)
            guest = context.guest or context.bound_type_id is not None
        await self._public.check_rules(
            call.type_id, settings, method, call.body, call.address, guest
        )

    async def _release_expired(self, call: Call) -> None:
        """Claims that were not reported on within the lease go back to the unused state."""
        now = datetime.now(UTC)
        assert call.route.spec.lease_seconds is not None
        cutoff = now - timedelta(seconds=call.route.spec.lease_seconds)
        async with self._factory() as work:
            if await work.public.release_expired(call.type_id, cutoff, now):
                await work.commit()

    async def _mode(self, call: Call, method: str) -> str:
        """Who the model lets call this one method (its own choice, else the defaults)."""
        async with self._factory() as work:
            settings = await work.public.settings(call.type_id)
        return effective_access(settings, method)

    async def _who(self, call: Call, method: str) -> tuple[DataActor, bool]:
        """The acting principal and whether it is a guest (public or key holder)."""
        kind = cast(Kind, group_of(method))
        mode = await self._mode(call, method)
        if call.actor is None:
            _, actor = await self._public.principal(call.model, kind, call.address, mode)
            return actor, True
        actor = replace(call.actor, forced_mode=mode)
        async with self._factory() as work:
            context = await work.public.access(actor, call.type_id)
        if kind in {"read", "edit"}:
            check_access(context, actor, call.type_id, kind)
        return actor, context.guest or context.bound_type_id is not None

    async def _record(self, call: Call) -> tuple[int, UUID]:
        seq = _integer(call.body.get("id"))
        async with self._factory() as work:
            record_id = await work.public.record_id(call.type_id, seq)
        if record_id is None:
            raise IdentityNotFound()
        return seq, record_id

    # -------------------------------------------------------------- write methods
    async def _create(self, call: Call) -> CallResult:
        data = _object(call.body.get("data"))
        actor, _ = await self._who(call, "create")
        saved = await self._records.submit(actor, call.type_id, uuid4(), data, call.request_id)
        return CallResult(201, {"code": 201, "message": "success", "id": saved.seq})

    async def _batch_create(self, call: Call) -> CallResult:
        items = call.body.get("data")
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH:
            raise DataValidationError()
        actor, _ = await self._who(call, "batchCreate")
        ids: list[int] = []
        errors: list[dict[str, object]] = []
        for index, item in enumerate(items):
            try:
                saved = await self._records.submit(
                    actor, call.type_id, uuid4(), _object(item), call.request_id
                )
                ids.append(saved.seq)
            except DataConflict as exc:
                errors.append({"index": index, "error": exc.code})
            except DataValidationError:
                errors.append({"index": index, "error": "VALIDATION_FAILED"})
        status = 201 if ids else 200
        return CallResult(
            status,
            {"code": status, "message": "success", "ids": ids, "errors": errors},
        )

    # -------------------------------------------------------------- read methods
    async def _get(self, call: Call) -> CallResult:
        actor, unbounded = await self._who(call, "get")
        _, record_id = await self._record(call)
        meta = await self._queries.get(actor, record_id, unbounded=unbounded)
        fields = await self._queries.payload(actor, record_id, call.request_id, unbounded=unbounded)
        spec = call.route.spec
        return _ok(data=row(meta, spec.status, fields, spec.editable, spec.states))

    async def _where(self, call: Call) -> tuple[tuple[str, str | int | float | bool], ...]:
        raw = call.body.get("where")
        if raw is None:
            return ()
        conditions = _object(raw)
        async with self._factory() as work:
            info = await work.public.model_info(call.type_id)
        listed = set(info["list_fields"])  # type: ignore[call-overload]
        found: list[tuple[str, str | int | float | bool]] = []
        for key, value in conditions.items():
            if key not in listed or not isinstance(value, str | int | float | bool):
                raise DataValidationError()  # only list-display fields can be filtered on
            found.append((key, value))
        return tuple(found)

    async def _filter(self, call: Call, *, paged: bool) -> RecordFilter:
        body = call.body
        status = body.get("status")
        if status is not None and not call.route.spec.status:
            raise DataValidationError()
        return RecordFilter(
            page=_integer(body.get("page", 1), 1, 999999999) if paged else 1,
            page_size=_integer(body.get("page_size", 20), 1, 100) if paged else 1,
            type_id=call.type_id,
            created_from=_instant(body.get("created_from")),
            created_to=_instant(body.get("created_to")),
            status=_route_state(call, status) if status is not None else None,
            where=await self._where(call),
            search=_search(body),
            after=_integer(body["after"], 0) if "after" in body else None,
        )

    async def _list(self, call: Call, method: str = "list") -> CallResult:
        actor, unbounded = await self._who(call, method)
        filters = await self._filter(call, paged=True)
        items, total = await self._queries.page(actor, filters, unbounded=unbounded)
        return _ok(
            data={
                "items": [
                    row(
                        item,
                        call.route.spec.status,
                        None,
                        call.route.spec.editable,
                        call.route.spec.states,
                    )
                    for item in items
                ],
                "total": total,
                "page": filters.page,
                "page_size": filters.page_size,
            }
        )

    async def _count(self, call: Call) -> CallResult:
        actor, unbounded = await self._who(call, "count")
        _, total = await self._queries.page(
            actor, await self._filter(call, paged=False), unbounded=unbounded
        )
        return _ok(data={"total": total})

    async def _state_stats(self, call: Call) -> CallResult:
        await self._who(call, "stateStats")
        async with self._factory() as work:
            counts = await work.public.state_counts(call.type_id)
        spec = call.route.spec
        return _ok(data={spec.state_code(s): counts.get(s, 0) for s in STATUSES})

    async def _schema(self, call: Call) -> CallResult:
        await self._who(call, "schema")
        async with self._factory() as work:
            info = await work.public.model_info(call.type_id)
        return _ok(data={**self._route_summary(call.route), "model": info})

    async def _route_schema(self, route: DataRoute) -> CallResult:
        async with self._factory() as work:
            models = await work.public.route_models(route.id)
        return _ok(data={**self._route_summary(route), "models": models})

    @staticmethod
    def _route_summary(route: DataRoute) -> dict[str, object]:
        spec = route.spec
        reserved = ["id", "created_at"]
        if spec.status:
            reserved.insert(1, "status")
        if spec.editable:
            reserved += ["updated_at", "version"]
        return {
            "route": spec.code,
            "methods": list(spec.methods),
            "reserved_fields": reserved,
            "states": [
                {"code": spec.state_code(base), "label": spec.states[base]["label"], "base": base}
                for base in STATUSES
            ]
            if spec.status
            else [],
            "lease_seconds": spec.lease_seconds,
        }

    async def _search(self, call: Call) -> CallResult:
        if _search(call.body) is None:
            raise DataValidationError()
        return await self._list(call, "search")

    async def _export(self, call: Call) -> CallResult:
        """Full contents in record-number order; ``after`` is the cursor from the last page."""
        actor, unbounded = await self._who(call, "export")
        limit = _integer(call.body.get("limit", 100), 1, 100)
        base = await self._filter(call, paged=False)
        filters = replace(base, page_size=limit, after=base.after or 0)
        items, _ = await self._queries.page(actor, filters, unbounded=unbounded)
        spec = call.route.spec
        rows = []
        for item in items:
            fields = await self._queries.payload(
                actor, item.id, call.request_id, unbounded=unbounded
            )
            rows.append(row(item, spec.status, fields, spec.editable, spec.states))
        cursor = items[-1].seq if len(items) == limit else None
        return _ok(data={"items": rows, "next_after": cursor})

    async def _import(self, call: Call) -> CallResult:
        actor = self._manager(call)
        await self._edits.require_manager(actor)
        items = call.body.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_IMPORT:
            raise DataValidationError()
        skip = call.body.get("skip_duplicates", True)
        if not isinstance(skip, bool):
            raise DataValidationError()
        created: list[int] = []
        duplicates = 0
        failed: list[dict[str, object]] = []
        for index, item in enumerate(items):
            try:
                saved = await self._records.submit(
                    actor, call.type_id, uuid4(), _object(item), call.request_id
                )
                created.append(saved.seq)
            except DataConflict as exc:
                if exc.code == "DATA_DUPLICATE" and skip:
                    duplicates += 1
                else:
                    failed.append({"index": index, "error": exc.code})
            except DataValidationError:
                failed.append({"index": index, "error": "VALIDATION_FAILED"})
        return _ok(created=len(created), duplicates=duplicates, failed=failed, ids=created)

    # -------------------------------------------------------------- state methods
    async def _update_state(self, call: Call, forced: Status | None = None) -> CallResult:
        requested = call.body.get("state")
        if requested is None and call.body.get("result") in {"succeeded", "released"}:
            # The older `result` call reported through `result: succeeded | released`.
            requested = "unused" if call.body["result"] == "released" else "succeeded"
        if forced is not None:
            target = forced
        elif call.body.get("state") is not None:
            target = _route_state(call, requested)
        else:
            target = _state(requested)  # the old `result` spelling is already a stored state
        seq, record_id = await self._record(call)
        actor, _ = await self._who(call, "release" if forced is not None else "updateState")
        if call.actor is not None and not actor.token and not actor.public:
            try:  # a manager may set any state
                await self._states.set_status(actor, record_id, target, call.request_id)
                return _ok()
            except IdentityForbidden:
                pass
        if target not in {"succeeded", "unused"}:
            raise IdentityForbidden()
        async with self._factory() as work:
            claim_id = await work.public.claim_for(call.type_id, seq, actor.user_id)
        if claim_id is None:
            raise IdentityNotFound()
        outcome: Literal["succeeded", "released"] = (
            "succeeded" if target == "succeeded" else "released"
        )
        await self._claims.report(actor, claim_id, outcome, call.request_id)
        return _ok()

    # -------------------------------------------------------------- edit methods
    async def _update(self, call: Call) -> CallResult:
        patch = _object(call.body.get("data"))
        version = call.body.get("version")
        pinned = None if version is None else _integer(version)
        actor, guest = await self._who(call, "update")
        seq, record_id = await self._record(call)

        def build(old: dict[str, Json]) -> dict[str, Json]:
            merged = {**old, **patch}
            return {key: value for key, value in merged.items() if value is not None}

        meta = await self._edits.edit(
            actor, call.type_id, record_id, build, pinned, call.request_id, guest=guest
        )
        return _ok(id=seq, version=meta.version)

    async def _increment(self, call: Call) -> CallResult:
        field = _text(call.body.get("field"))
        by = call.body.get("by", 1)
        if isinstance(by, bool) or not isinstance(by, int | float) or abs(by) > 2**53:
            raise DataValidationError()
        version = call.body.get("version")
        pinned = None if version is None else _integer(version)
        actor, guest = await self._who(call, "increment")
        seq, record_id = await self._record(call)
        result: dict[str, Json] = {}

        def build(old: dict[str, Json]) -> dict[str, Json]:
            current = old.get(field)
            if isinstance(current, bool) or not isinstance(current, int | float):
                raise DataValidationError()
            result["value"] = current + by
            return {**old, field: current + by}

        meta = await self._edits.edit(
            actor, call.type_id, record_id, build, pinned, call.request_id, guest=guest
        )
        return _ok(id=seq, value=result["value"], version=meta.version)

    async def _upsert(self, call: Call) -> CallResult:
        data = _object(call.body.get("data"))
        async with self._factory() as work:
            info = await work.public.model_info(call.type_id)
        if info["dedup"] != "fields":
            raise DataValidationError()  # upsert needs fields that identify a record
        actor, guest = await self._who(call, "upsert")
        existing = await self._edits.locate(actor, call.type_id, data)
        if existing is not None:
            seq = await self._seq(existing)
            meta = await self._edits.edit(
                actor,
                call.type_id,
                existing,
                lambda _old: data,
                None,
                call.request_id,
                guest=guest,
                any_owner=True,
            )
            return _ok(id=seq, created=False, version=meta.version)
        writer, _ = await self._who(call, "create")  # creating also needs write access
        saved = await self._records.submit(writer, call.type_id, uuid4(), data, call.request_id)
        return CallResult(
            201, {"code": 201, "message": "success", "id": saved.seq, "created": True, "version": 1}
        )

    async def _seq(self, record_id: UUID) -> int:
        async with self._factory() as work:
            seq = await work.public.record_seq(record_id)
        if seq is None:
            raise IdentityNotFound()
        return seq

    async def _exists(self, call: Call) -> CallResult:
        data = _object(call.body.get("data"))
        actor, _ = await self._who(call, "exists")
        found = await self._edits.locate(actor, call.type_id, data)
        return _ok(
            data={
                "exists": found is not None,
                "id": None if found is None else await self._seq(found),
            }
        )

    def _manager(self, call: Call) -> DataActor:
        if call.actor is None:
            raise AuthenticationFailed()
        return call.actor

    async def _delete(self, call: Call) -> CallResult:
        actor = self._manager(call)
        seq, record_id = await self._record(call)
        removed = await self._edits.delete(actor, call.type_id, [record_id], call.request_id)
        if not removed:
            raise IdentityNotFound()
        return _ok(id=seq)

    async def _batch_delete(self, call: Call) -> CallResult:
        actor = self._manager(call)
        ids = call.body.get("ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_BATCH:
            raise DataValidationError()
        numbers = [_integer(value) for value in ids]
        if len(set(numbers)) != len(numbers):
            raise DataValidationError()
        found: list[UUID] = []
        errors: list[dict[str, object]] = []
        for seq in numbers:
            async with self._factory() as work:
                record_id = await work.public.record_id(call.type_id, seq)
            if record_id is None:
                errors.append({"id": seq, "error": "NOT_FOUND"})
            else:
                found.append(record_id)
        deleted = (
            await self._edits.delete(actor, call.type_id, found, call.request_id) if found else 0
        )
        return _ok(deleted=deleted, errors=errors)

    async def _clear(self, call: Call) -> CallResult:
        actor = self._manager(call)
        if call.body.get("confirm") != call.model:
            raise DataValidationError()  # the model code must be repeated as confirmation
        removed = await self._edits.clear(actor, call.type_id, call.request_id)
        return _ok(deleted=removed)

    async def _release(self, call: Call) -> CallResult:
        return await self._update_state(call, forced="unused")

    async def _batch_update_state(self, call: Call) -> CallResult:
        if call.actor is None:
            raise AuthenticationFailed()
        target = _route_state(call, call.body.get("state"))
        ids = call.body.get("ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_BATCH:
            raise DataValidationError()
        numbers = [_integer(value) for value in ids]
        if len(set(numbers)) != len(numbers):
            raise DataValidationError()
        updated, errors = 0, []
        for seq in numbers:
            async with self._factory() as work:
                record_id = await work.public.record_id(call.type_id, seq)
            if record_id is None:
                errors.append({"id": seq, "error": "NOT_FOUND"})
                continue
            try:
                await self._states.set_status(call.actor, record_id, target, call.request_id)
                updated += 1
            except StateConflict:
                errors.append({"id": seq, "error": "DATA_STATE_CONFLICT"})
        return _ok(updated=updated, errors=errors)

    async def _claim(self, call: Call) -> CallResult:
        order = call.body.get("order")
        if order is not None and order not in ORDERS:
            raise DataValidationError()
        actor, _ = await self._who(call, "claim")
        result, _ = await self._claims.allocate(
            actor,
            call.type_id,
            uuid4(),
            call.request_id,
            order,  # type: ignore[arg-type]
        )
        if result.outcome != "allocated" or result.record_id is None:
            return CallResult(200, {"code": 200, "message": "no_data", "data": None})
        fields = await self._claims.payload(actor, result.id, call.request_id)
        async with self._factory() as work:
            seq = await work.public.record_seq(result.record_id)
        if seq is None:
            raise IdentityNotFound()
        return _ok(data={"id": seq, **fields})


HANDLERS: dict[str, Handler] = {
    "create": RouteCallService._create,
    "batchCreate": RouteCallService._batch_create,
    "get": RouteCallService._get,
    "list": RouteCallService._list,
    "count": RouteCallService._count,
    "schema": RouteCallService._schema,
    "stateStats": RouteCallService._state_stats,
    "updateState": RouteCallService._update_state,
    "release": RouteCallService._release,
    "batchUpdateState": RouteCallService._batch_update_state,
    "claim": RouteCallService._claim,
    "update": RouteCallService._update,
    "increment": RouteCallService._increment,
    "upsert": RouteCallService._upsert,
    "exists": RouteCallService._exists,
    "delete": RouteCallService._delete,
    "batchDelete": RouteCallService._batch_delete,
    "clear": RouteCallService._clear,
    "search": RouteCallService._search,
    "export": RouteCallService._export,
    "import": RouteCallService._import,
}
