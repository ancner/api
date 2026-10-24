"""Create and seed the schema on SQLite (development only).

PostgreSQL schemas are owned by Alembic migrations 0001-0006. SQLite cannot run those
(PG functions/triggers/regex checks), so local development builds the same tables from the
shared Core metadata and seeds the identical fixed roles and permissions.
"""

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

import api_platform.infrastructure.claim_schema  # noqa: F401  (registers tables)
import api_platform.infrastructure.data_schema  # noqa: F401
import api_platform.infrastructure.task_schema  # noqa: F401
from api_platform.infrastructure.identity_schema import (
    identity_guard,
    metadata,
    permissions,
    role_permissions,
    roles,
)

_PG_ONLY = ("~", "jsonb_", "octet_length", "::", "interval", "ANY(", "ARRAY")

ROLES = {
    "super_admin": ("f11f0ef7-df86-4c63-bad1-716b1739c543", "human"),
    "admin": ("606a7aaf-65e0-4a64-a731-af76327138c7", "human"),
    "user": ("35d9b446-2e77-47f3-90f2-ce88d49beeab", "human"),
    "api_user": ("193e1344-341e-40da-9d2c-38c3572afbec", "machine"),
}

# (code, id, machine_allowed)
IDENTITY_PERMISSIONS = [
    ("profile.read", "2ecd16c7-0d26-4e87-91ba-b610f0180ae2", True),
    ("profile.password.change", "fcb43719-0118-433d-b173-d4855b6c8e46", False),
    ("session.read", "bf764c0d-71b8-4700-a2d6-0533302cc988", False),
    ("session.revoke", "d20c75ad-d8f9-49a6-b6e4-992ec8cb70ad", False),
    ("user.read", "819669b7-2a41-4c2e-823e-b570ea997457", False),
    ("user.create", "914f9833-bb48-4178-918b-b1a5558eae42", False),
    ("user.status.update", "d34cf40a-9ab3-4b45-8ac8-f71e2c406abf", False),
    ("user.role.update", "33d43d68-e2f5-48d5-ae76-353d85b4f7be", False),
    ("user.password.reset", "bab1c589-17a5-4410-8f3b-b620f41a0bb8", False),
    ("token.read", "8098fa38-fd2c-4035-a272-24041da85f95", False),
    ("token.issue", "a9ebb36b-598f-4c1e-b20d-485fb125f1c3", False),
    ("token.revoke", "036ae3c2-5d74-4ebe-bc78-4aa0bb04ed9c", False),
    ("audit.read", "728e5175-5688-4612-b32f-d57b69700bf7", False),
]
DATA_CODES = ("data.type.read", "data.type.manage", "data.submit", "data.read", "data.payload.read")
CLAIM_CODES = ("data.publish.manage", "data.claim", "data.claim.read", "data.claim.payload.read")

_USER_CODES = {
    "profile.read", "profile.password.change", "session.read", "session.revoke",
    "user.read", "token.read", "token.issue", "token.revoke",
}  # fmt: skip


def _portable_metadata() -> sa.MetaData:
    target = sa.MetaData()
    for table in metadata.sorted_tables:
        copy = table.to_metadata(target)
        for constraint in list(copy.constraints):
            text = str(getattr(constraint, "sqltext", ""))
            if isinstance(constraint, sa.CheckConstraint) and any(t in text for t in _PG_ONLY):
                copy.constraints.discard(constraint)
        for index in copy.indexes:
            where = index.dialect_options["postgresql"]["where"]
            if where is not None:
                index.dialect_options["sqlite"]["where"] = where
    return target


def _grants() -> list[tuple[str, str]]:
    grants: list[tuple[str, str]] = []
    for code, _, _ in IDENTITY_PERMISSIONS:
        if code != "audit.read":
            grants.append(("admin", code))
        grants.append(("super_admin", code))
        if code in _USER_CODES:
            grants.append(("user", code))
    grants.append(("api_user", "profile.read"))
    for code in (*DATA_CODES, *CLAIM_CODES):
        manage = code in {"data.type.manage", "data.publish.manage"}
        for role in ("super_admin", "admin", "user", "api_user"):
            if role == "super_admin" or not manage:
                grants.append((role, code))
    return grants


def _permission_rows() -> list[tuple[str, str, bool]]:
    rows = list(IDENTITY_PERMISSIONS)
    for index, code in enumerate(DATA_CODES, 1):
        rows.append((code, f"2e9ec162-e2ca-4c14-a99a-{index:012d}", code != "data.type.manage"))
    for index, code in enumerate(CLAIM_CODES, 1):
        rows.append((code, f"904b0082-2721-4dc4-a9b1-{index:012d}", code != "data.publish.manage"))
    return rows


async def create_sqlite_schema(engine: AsyncEngine) -> bool:
    """Create tables and fixed seed rows once. Returns False when already initialised."""
    async with engine.connect() as probe:
        existing = await probe.run_sync(lambda c: sa.inspect(c).has_table("roles"))
    if existing:
        return False
    async with engine.begin() as connection:
        await connection.run_sync(_portable_metadata().create_all)
        await connection.execute(
            sa.insert(roles),
            [{"id": UUID(i), "code": c, "principal_type": p} for c, (i, p) in ROLES.items()],
        )
        perms = _permission_rows()
        await connection.execute(
            sa.insert(permissions),
            [{"id": UUID(i), "code": c, "machine_allowed": m} for c, i, m in perms],
        )
        ids = {c: i for c, i, _ in perms}
        await connection.execute(
            sa.insert(role_permissions),
            [{"role_id": UUID(ROLES[r][0]), "permission_id": UUID(ids[c])} for r, c in _grants()],
        )
        await connection.execute(sa.insert(identity_guard), [{"id": 1}])
    return True
