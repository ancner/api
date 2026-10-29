"""Record status, claim rules and model access, run end-to-end on the local SQLite stack.

These exercise the real services and SQL (not mocks). SQLite has no row locks, so concurrency
guarantees (SKIP LOCKED) still need the PostgreSQL integration suite; everything else here --
ordering, repeat rotation, state transitions, access gating, keys, public access -- is the
same code that runs in production.
"""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from api_platform.application.data_access import AccessKeyService, PublicService
from api_platform.application.data_claims import ClaimService
from api_platform.application.data_records import RecordService
from api_platform.application.data_states import StateConflict, StateService
from api_platform.application.data_types import DataActor
from api_platform.application.identity_sessions import (
    AuthenticationFailed,
    AuthenticationRateLimited,
)
from api_platform.application.identity_tokens import IdentityForbidden, IdentityNotFound
from api_platform.dev.schema import create_sqlite_schema
from api_platform.dev.sqlite_compat import install_connection_hooks
from api_platform.infrastructure.credentials import issue_credential
from api_platform.infrastructure.data_access import access_work, public_work
from api_platform.infrastructure.data_claims import claim_work
from api_platform.infrastructure.data_crypto import AeadDataProtector, KeyRing
from api_platform.infrastructure.data_json import JcsCanonicalizer, decode_payload
from api_platform.infrastructure.data_keys import register_bindings
from api_platform.infrastructure.data_records import SqlRecordWork
from api_platform.infrastructure.data_schema import OPEN_ROUTE_ID, data_types
from api_platform.infrastructure.data_states import state_work
from api_platform.infrastructure.data_types import SqlDataTypeWork
from api_platform.infrastructure.identity_schema import (
    api_token_permissions,
    api_tokens,
    auth_sessions,
    permissions,
    roles,
    users,
)
from api_platform.infrastructure.status_schema import data_record_states, data_type_settings
from api_platform.infrastructure.token_security import CredentialTokenSecurity
from api_platform.infrastructure.token_vault import AeadTokenVault

CLAIMER_SCOPES = {"data.submit", "data.claim", "data.claim.read", "data.claim.payload.read"}
RING = KeyRing({"e1": bytes(range(32))}, {"d1": bytes(range(32, 64))}, "e1", "d1")


class FakeLimiter:
    def __init__(self) -> None:
        self.calls: dict[str, int] = {}
        self.windows: dict[str, int] = {}

    async def check(self, key: str, limit: int, window: int = 60) -> None:
        self.windows[key] = window
        self.calls[key] = self.calls.get(key, 0) + 1
        if self.calls[key] > limit:
            raise AuthenticationRateLimited


@dataclass
class Env:
    engine: AsyncEngine
    sessions: async_sessionmaker
    type_id: UUID
    admin: DataActor
    records: RecordService
    claims: ClaimService
    states: StateService
    keys: AccessKeyService
    public: PublicService
    limiter: FakeLimiter

    async def user_actor(self, scopes: set[str] = CLAIMER_SCOPES) -> DataActor:
        """A machine account with an API token (the normal 'member' way to call the API)."""
        user_id, credential, now = uuid4(), issue_credential("api_token"), datetime.now(UTC)
        async with self.sessions() as session, session.begin():
            role = await session.scalar(sa.select(roles.c.id).where(roles.c.code == "api_user"))
            await session.execute(
                users.insert().values(
                    id=user_id,
                    username=f"m-{user_id.hex[:10]}",
                    display_name="member",
                    principal_type="machine",
                    role_id=role,
                    status="active",
                    password_hash=None,
                    must_change_password=False,
                    password_expires_at=None,
                    auth_epoch=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.execute(
                api_tokens.insert().values(
                    id=credential.id,
                    user_id=user_id,
                    name="t",
                    secret_digest=credential.digest,
                    created_at=now,
                    expires_at=now + timedelta(days=1),
                    created_by=user_id,
                )
            )
            for code in scopes:
                pid = await session.scalar(
                    sa.select(permissions.c.id).where(permissions.c.code == code)
                )
                await session.execute(
                    api_token_permissions.insert().values(token_id=credential.id, permission_id=pid)
                )
        return DataActor(user_id, credential.id, token=True, digest=credential.digest)

    async def submit(self, actor: DataActor, label: str) -> UUID:
        # Windows clocks tick in ~16 ms steps; equal timestamps would make FIFO order a coin flip.
        await asyncio.sleep(0.02)
        meta = await self.records.submit(actor, self.type_id, uuid4(), {"label": label}, "req")
        return meta.id

    async def claim(self, actor: DataActor, order=None) -> tuple[str, str | None]:
        result, _ = await self.claims.allocate(actor, self.type_id, uuid4(), "req", order)
        if result.record_id is None:
            return result.outcome, None
        payload = await self.claims.payload(actor, result.id, "req")
        return result.outcome, str(payload["label"])

    async def status_of(self, record_id: UUID) -> str:
        async with self.sessions() as session:
            return str(
                await session.scalar(
                    sa.select(data_record_states.c.status).where(
                        data_record_states.c.record_id == record_id
                    )
                )
            )

    async def set_rules(self, **changes: object) -> None:
        await self.states.update_settings(self.admin, self.type_id, changes, "req")


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("API_REAUTH_REQUIRED", "false")
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'flow.db').as_posix()}")
    install_connection_hooks(engine.sync_engine)
    await create_sqlite_schema(engine)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(UTC)
    admin_id, session_id, type_id = uuid4(), uuid4(), uuid4()
    async with sessions() as session, session.begin():
        await register_bindings(session, RING)
        role = await session.scalar(sa.select(roles.c.id).where(roles.c.code == "super_admin"))
        await session.execute(
            users.insert().values(
                id=admin_id,
                username="root-admin",
                display_name="admin",
                principal_type="human",
                role_id=role,
                status="active",
                password_hash="x",
                must_change_password=False,
                password_expires_at=None,
                auth_epoch=1,
                created_at=now,
                updated_at=now,
            )
        )
        await session.execute(
            auth_sessions.insert().values(
                id=session_id,
                user_id=admin_id,
                auth_epoch=1,
                csrf_nonce=bytes(32),
                created_at=now,
                last_refreshed_at=now,
                idle_expires_at=now + timedelta(hours=1),
                absolute_expires_at=now + timedelta(days=1),
                reauthenticated_at=now,
            )
        )
        await session.execute(
            data_types.insert().values(
                id=type_id,
                code="pool",
                name="Pool",
                status="active",
                revision=2,
                route_id=OPEN_ROUTE_ID,
                frozen_at=now,
                definition={
                    "mode": "content",
                    "scope": "type",
                    "canonical_version": "jcs-1",
                    "pointers": [],
                    "fields": [{"pointer": "/label", "kinds": ["string"], "required": True}],
                    "projections": [
                        {"code": "label", "pointer": "/label", "low_sensitivity": True}
                    ],
                },
                canonical_version="jcs-1",
                dedup_purpose="dedup",
                dedup_key_id="d1",
                creator_id=admin_id,
                created_at=now,
                updated_at=now,
            )
        )
    protector = AeadDataProtector(RING, JcsCanonicalizer())
    records = RecordService(lambda: SqlRecordWork(sessions), protector, JcsCanonicalizer())
    claims = ClaimService(lambda: claim_work(sessions), protector, decode_payload)
    limiter = FakeLimiter()
    yield Env(
        engine,
        sessions,
        type_id,
        DataActor(
            admin_id, session_id, access_expires_at=datetime.now(UTC) + timedelta(minutes=30)
        ),
        records,
        claims,
        StateService(lambda: state_work(sessions)),
        AccessKeyService(
            lambda: access_work(sessions), CredentialTokenSecurity(), AeadTokenVault(RING)
        ),
        PublicService(lambda: public_work(sessions), records, claims, limiter),
        limiter,
    )
    await engine.dispose()


async def test_new_records_start_unused_and_claims_follow_the_default_fifo_order(env: Env) -> None:
    worker = await env.user_actor()
    ids = [await env.submit(worker, label) for label in ("a", "b", "c")]
    assert [await env.status_of(i) for i in ids] == ["unused"] * 3
    assert [await env.claim(worker) for _ in range(4)] == [
        ("allocated", "a"),
        ("allocated", "b"),
        ("allocated", "c"),
        ("no_candidate", None),
    ]
    assert [await env.status_of(i) for i in ids] == ["used"] * 3


async def test_lifo_and_random_orders_and_per_request_override(env: Env) -> None:
    worker = await env.user_actor()
    for label in ("a", "b", "c", "d"):
        await env.submit(worker, label)
    await env.set_rules(default_order="lifo")
    assert (await env.claim(worker))[1] == "d"
    assert (await env.claim(worker, "fifo"))[1] == "a"  # temporary override of the default
    await env.set_rules(default_order="random")
    seen = {(await env.claim(worker))[1], (await env.claim(worker))[1]}
    assert seen == {"b", "c"}  # random still never repeats a handed-out record


async def test_repeat_models_rotate_without_changing_status(env: Env) -> None:
    worker = await env.user_actor()
    ids = [await env.submit(worker, label) for label in ("a", "b", "c")]
    await env.set_rules(allow_repeat_claim=True)
    labels = [(await env.claim(worker))[1] for _ in range(7)]
    assert labels == ["a", "b", "c", "a", "b", "c", "a"]  # never the same record twice in a row
    assert [await env.status_of(i) for i in ids] == ["unused"] * 3
    async with env.sessions() as session:
        counts = (
            await session.scalars(
                sa.select(data_record_states.c.claim_count).order_by(
                    data_record_states.c.created_at
                )
            )
        ).all()
    assert counts == [3, 2, 2]


async def test_disabled_records_are_never_handed_out_and_can_be_restored(env: Env) -> None:
    worker = await env.user_actor()
    first, second = await env.submit(worker, "a"), await env.submit(worker, "b")
    await env.states.set_status(env.admin, first, "disabled", "req")
    assert (await env.claim(worker))[1] == "b"
    assert (await env.claim(worker)) == ("no_candidate", None)
    await env.states.set_status(env.admin, first, "unused", "req")
    assert (await env.claim(worker))[1] == "a"
    assert await env.status_of(second) == "used"


async def test_only_managers_change_status_and_unknown_records_are_not_found(env: Env) -> None:
    worker = await env.user_actor()
    record = await env.submit(worker, "a")
    with pytest.raises(IdentityForbidden):
        await env.states.set_status(worker, record, "disabled", "req")
    with pytest.raises(IdentityNotFound):
        await env.states.set_status(env.admin, uuid4(), "disabled", "req")


async def test_claimant_reports_success_or_releases_only_their_own_claim(env: Env) -> None:
    worker, other = await env.user_actor(), await env.user_actor()
    first = await env.submit(worker, "a")
    await env.submit(worker, "b")
    claim_a, _ = await env.claims.allocate(worker, env.type_id, uuid4(), "req")
    claim_b, _ = await env.claims.allocate(worker, env.type_id, uuid4(), "req")
    with pytest.raises(IdentityNotFound):  # someone else's claim
        await env.claims.report(other, claim_a.id, "succeeded", "req")
    done = await env.claims.report(worker, claim_a.id, "succeeded", "req")
    assert (done.previous, done.current) == ("used", "succeeded")
    assert (await env.claims.report(worker, claim_a.id, "succeeded", "req")).current == "succeeded"
    assert await env.status_of(first) == "succeeded"
    with pytest.raises(StateConflict):  # a finished record cannot be handed back
        await env.claims.report(worker, claim_a.id, "released", "req")
    released = await env.claims.report(worker, claim_b.id, "released", "req")
    assert released.current == "unused"
    assert (await env.claim(other))[1] == "b"  # the released record can be claimed again


async def test_model_access_modes_gate_key_holders_and_guest_principals(env: Env) -> None:
    worker = await env.user_actor()
    await env.submit(worker, "a")
    issued = await env.keys.issue(
        env.admin,
        env.type_id,
        "partner",
        frozenset({"data.claim", "data.claim.payload.read"}),
        7,
        "r",
    )
    holder = DataActor(
        issued.metadata.user_id,
        issued.metadata.id,
        token=True,
        digest=CredentialTokenSecurity().parse(issued.token).digest,
    )
    # Default mode "members": a key is refused until the model opts in.
    with pytest.raises(IdentityForbidden):
        await env.claims.allocate(holder, env.type_id, uuid4(), "req")
    await env.set_rules(claim_access="key")
    outcome, label = await env.claim(holder)
    assert (outcome, label) == ("allocated", "a")
    # A key never reaches another model, and members are unaffected by the mode.
    other_type = uuid4()
    async with env.sessions() as session, session.begin():
        await session.execute(
            data_types.insert().values(
                id=other_type,
                code="other",
                name="O",
                status="active",
                revision=2,
                route_id=OPEN_ROUTE_ID,
                frozen_at=datetime.now(UTC),
                definition={"mode": "content", "scope": "type"},
                canonical_version="jcs-1",
                dedup_purpose="dedup",
                dedup_key_id="d1",
                creator_id=env.admin.user_id,
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )
    with pytest.raises(IdentityForbidden):
        await env.claims.allocate(holder, other_type, uuid4(), "req")
    assert (await env.claim(worker))[0] == "no_candidate"
    # Revoking the key stops it at once.
    await env.keys.revoke(env.admin, env.type_id, issued.metadata.id, "r")
    with pytest.raises(AuthenticationFailed):  # the revoked token no longer authenticates
        await env.claims.allocate(holder, env.type_id, uuid4(), "req")


async def test_keys_can_be_listed_and_read_back_only_while_valid(env: Env) -> None:
    issued = await env.keys.issue(env.admin, env.type_id, "k", frozenset({"data.submit"}), 7, "r")
    listed = await env.keys.keys(env.admin, env.type_id)
    assert [k.id for k in listed] == [issued.metadata.id] and listed[0].revealable
    assert await env.keys.reveal(env.admin, env.type_id, issued.metadata.id, "r") == issued.token
    worker = await env.user_actor()
    with pytest.raises(IdentityForbidden):
        await env.keys.keys(worker, env.type_id)
    with pytest.raises(DataValidationError_()):
        await env.keys.issue(env.admin, env.type_id, "bad", frozenset({"data.type.manage"}), 7, "r")
    await env.keys.revoke(env.admin, env.type_id, issued.metadata.id, "r")
    with pytest.raises(IdentityNotFound):
        await env.keys.reveal(env.admin, env.type_id, issued.metadata.id, "r")


def DataValidationError_():  # noqa: N802 - local alias keeps the import list short
    from api_platform.domain.data_rules import DataValidationError

    return DataValidationError


async def test_public_access_is_closed_by_default_and_rate_limited_when_open(env: Env) -> None:
    with pytest.raises(IdentityNotFound):  # indistinguishable from an unknown model
        await env.public.submit("pool", {"label": "x"}, None, "1.2.3.4", "r")
    await env.set_rules(submit_access="public", claim_access="public", public_rate_limit=3)
    saved = await env.public.submit("pool", {"label": "x"}, None, "1.2.3.4", "r")
    claim = await env.public.claim("pool", None, None, "1.2.3.4", "r")
    assert claim.claim.outcome == "allocated" and claim.payload == {"label": "x"}
    done = await env.public.report("pool", claim.claim.id, "succeeded", "1.2.3.4", "r")
    assert done.current == "succeeded" and await env.status_of(saved.id) == "succeeded"
    with pytest.raises(AuthenticationRateLimited):  # 4th call in the window from this address
        await env.public.submit("pool", {"label": "y"}, None, "1.2.3.4", "r")
    await env.public.submit("pool", {"label": "z"}, None, "5.6.7.8", "r")  # others unaffected
    with pytest.raises(IdentityNotFound):
        await env.public.submit("no-such-model", {"label": "x"}, None, "1.2.3.4", "r")


async def test_public_submit_is_idempotent_for_a_client_supplied_id_and_dedups(env: Env) -> None:
    from api_platform.application.data_records import DataConflict

    await env.set_rules(submit_access="public")
    submission = uuid4()
    await env.public.submit("pool", {"label": "x"}, submission, "1.1.1.1", "r")
    with pytest.raises(DataConflict) as same_id:
        await env.public.submit("pool", {"label": "x"}, submission, "1.1.1.1", "r")
    assert same_id.value.code == "DATA_SUBMISSION_CONFLICT"
    with pytest.raises(DataConflict) as same_content:
        await env.public.submit("pool", {"label": "x"}, None, "1.1.1.1", "r")
    assert same_content.value.code == "DATA_DUPLICATE"


async def test_settings_are_validated_audited_and_default_when_absent(env: Env) -> None:
    from api_platform.domain.data_rules import DataValidationError

    base = await env.states.get_settings(env.admin, env.type_id)
    # A model with no override inherits the route (members-only for the built-in route).
    assert (base.allow_repeat_claim, base.default_order, base.submit_access) == (
        False,
        "fifo",
        None,
    )
    assert (base.effective_submit, base.effective_claim) == ("members", "members")
    for bad in (
        {"default_order": "newest"},
        {"submit_access": "anyone"},
        {"public_rate_limit": 0},
        {"x": 1},
        {},
    ):
        with pytest.raises(DataValidationError):
            await env.set_rules(**bad)
    await env.set_rules(allow_repeat_claim=True, public_rate_limit=None)
    assert (await env.states.get_settings(env.admin, env.type_id)).allow_repeat_claim
    worker = await env.user_actor()
    with pytest.raises(IdentityForbidden):
        await env.states.update_settings(worker, env.type_id, {"allow_repeat_claim": False}, "r")
    async with env.sessions() as session:
        actions = set(
            await session.scalars(
                sa.text(
                    "select action from security_audit_events where action like 'data.settings%'"
                )
            )
        )
        assert actions == {"data.settings.update"}
        rows = await session.scalar(sa.select(sa.func.count()).select_from(data_type_settings))
        assert rows == 1


async def test_models_can_be_renamed_and_deleted_with_their_data_only_when_confirmed(
    env: Env,
) -> None:
    from api_platform.application.data_types import (
        DataPolicyChanged,
        DataTypeNotEmpty,
        DataTypeService,
    )

    types = DataTypeService(lambda: SqlDataTypeWork(env.sessions), "d1")
    worker = await env.user_actor()
    await env.submit(worker, "a")
    await env.claim(worker)
    key = await env.keys.issue(env.admin, env.type_id, "guest", {"data.submit"}, 7, "req")
    assert key.token

    renamed = await types.rename(env.admin, env.type_id, 2, "  Renamed pool ".strip(), "req")
    assert (renamed.name, renamed.revision, renamed.status) == ("Renamed pool", 3, "active")
    with pytest.raises(DataPolicyChanged):
        await types.rename(env.admin, env.type_id, 2, "stale", "req")
    with pytest.raises(IdentityForbidden):
        await types.rename(worker, env.type_id, 3, "nope", "req")

    # Data present: refuse unless the caller confirms the loss, and nothing is half-deleted.
    with pytest.raises(DataTypeNotEmpty) as refused:
        await types.delete(env.admin, env.type_id, False, "req")
    assert refused.value.records == 1
    with pytest.raises(IdentityForbidden):
        await types.delete(worker, env.type_id, True, "req")
    assert await types.delete(env.admin, env.type_id, True, "req") == 1

    async with env.sessions() as session:
        for table in ("data_types", "data_records", "data_record_states", "data_access_keys"):
            assert await session.scalar(sa.text(f"select count(*) from {table}")) == 0
        assert await session.scalar(sa.text("select count(*) from data_claim_requests")) == 0
        revoked = await session.scalar(
            sa.text("select count(*) from api_tokens where revoked_at is not null")
        )
        assert revoked == 1
        actions = set(
            await session.scalars(
                sa.text("select action from security_audit_events where action like 'data.type.%'")
            )
        )
        assert {"data.type.rename", "data.type.delete"} <= actions
    with pytest.raises(IdentityNotFound):
        await types.delete(env.admin, env.type_id, True, "req")


async def test_an_empty_model_deletes_without_confirmation(env: Env) -> None:
    from api_platform.application.data_types import DataTypeService

    types = DataTypeService(lambda: SqlDataTypeWork(env.sessions), "d1")
    assert await types.delete(env.admin, env.type_id, False, "req") == 0


async def test_keys_can_be_unlimited_implied_payload_scope_and_deleted(env: Env) -> None:
    unlimited = await env.keys.issue(env.admin, env.type_id, "forever", {"data.claim"}, None, "r")
    assert unlimited.metadata.expires_at.year >= 2100
    assert "data.claim.payload.read" in unlimited.metadata.scopes
    limited = await env.keys.issue(env.admin, env.type_id, "week", {"data.submit"}, 7, "r")
    assert limited.metadata.expires_at < unlimited.metadata.expires_at
    assert len(await env.keys.keys(env.admin, env.type_id)) == 2
    await env.keys.remove(env.admin, env.type_id, unlimited.metadata.id, "r")
    left = await env.keys.keys(env.admin, env.type_id)
    assert [k.name for k in left] == ["week"]
    async with env.sessions() as session:
        revoked = await session.scalar(
            sa.select(api_tokens.c.revoked_at).where(api_tokens.c.id == unlimited.metadata.id)
        )
    assert revoked is not None  # a deleted key can never authenticate again
    with pytest.raises(IdentityNotFound):
        await env.keys.remove(env.admin, env.type_id, unlimited.metadata.id, "r")


async def test_record_numbers_are_per_model_sequential_and_rolled_back_with_failures(
    env: Env,
) -> None:
    from api_platform.application.data_records import DataConflict

    worker = await env.user_actor()
    meta = [
        await env.records.submit(worker, env.type_id, uuid4(), {"label": s}, "r")
        for s in ("a", "b", "c")
    ]
    assert [m.seq for m in meta] == [1, 2, 3]
    # A rejected duplicate must not burn a number.
    with pytest.raises(DataConflict):
        await env.records.submit(worker, env.type_id, uuid4(), {"label": "a"}, "r")
    again = await env.records.submit(worker, env.type_id, uuid4(), {"label": "d"}, "r")
    assert again.seq == 4
    async with env.sessions() as session:
        nxt = await session.scalar(
            sa.select(data_types.c.next_seq).where(data_types.c.id == env.type_id)
        )
    assert nxt == 5


async def test_models_can_start_numbering_anywhere_and_reject_bad_starts(env: Env) -> None:
    from api_platform.application.data_types import DataTypeService
    from api_platform.domain.data_definition import decode_definition
    from api_platform.domain.data_rules import DataValidationError

    types = DataTypeService(lambda: SqlDataTypeWork(env.sessions), "d1")
    policy = decode_definition({"mode": "content", "scope": "type"})
    for bad in (0, -5, True, 2**60):
        with pytest.raises(DataValidationError):
            await types.create(env.admin, "start_bad", "Bad", policy, "r", bad)
    made = await types.create(env.admin, "start_1000", "Start", policy, "r", 1000)
    assert (made.seq_start, made.next_seq) == (1000, 1000)
    again = await types.get(env.admin, made.id)
    assert (again.seq_start, again.next_seq) == (1000, 1000)
    await types.status(env.admin, made.id, 1, "active", "r")
    worker = await env.user_actor()
    first = await env.records.submit(worker, made.id, uuid4(), {"a": 1}, "r")
    second = await env.records.submit(worker, made.id, uuid4(), {"a": 2}, "r")
    assert (first.seq, second.seq) == (1000, 1001)
    # Numbering is per model: the original model is untouched.
    assert (await env.submit(worker, "z")) is not None
