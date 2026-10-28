"""ADR-047 R1: routes (outermost address) own methods, capabilities and default access.

Frozen snapshot; no application mapping imports. Every existing model joins the built-in
route ``open`` (preset "pool": status + claimable), whose bound methods and members-only
access reproduce today's behaviour. Per-model submit/claim access becomes an optional
override (NULL = inherit the route); existing explicit values are kept untouched.
"""

from datetime import UTC, datetime
from uuid import UUID

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision = "0010_data_routes"
down_revision = "0009_record_numbers"
branch_labels = None
depends_on = None

OPEN_ROUTE_ID = UUID("5e1d5a9c-7a4b-4c1e-9a52-0a0e0000a001")
POOL_METHODS = [
    "create",
    "batchCreate",
    "get",
    "list",
    "count",
    "schema",
    "stateStats",
    "updateState",
    "batchUpdateState",
    "claim",
    "release",
]


def upgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    routes = op.create_table(
        "data_routes",
        sa.Column("id", PGUUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("preset", sa.String(16), nullable=False),
        sa.Column("has_status", sa.Boolean(), nullable=False),
        sa.Column("claimable", sa.Boolean(), nullable=False),
        sa.Column("editable", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("methods", JSONB(), nullable=False),
        sa.Column("access", JSONB(), nullable=False),
        sa.Column("public_rate_limit", sa.Integer(), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("creator_id", PGUUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_data_routes")),
        sa.ForeignKeyConstraint(
            ["creator_id"],
            ["users.id"],
            name=op.f("fk_data_routes_creator_id_users"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("code", name=op.f("uq_data_routes_code")),
        sa.CheckConstraint("code ~ '^[a-z][a-z0-9_-]{2,31}$'", name=op.f("ck_data_routes_code")),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 100", name=op.f("ck_data_routes_name")),
        sa.CheckConstraint(
            "NOT claimable OR has_status", name=op.f("ck_data_routes_claimable_needs_status")
        ),
        sa.CheckConstraint("jsonb_typeof(methods) = 'array'", name=op.f("ck_data_routes_methods")),
        sa.CheckConstraint("jsonb_typeof(access) = 'object'", name=op.f("ck_data_routes_access")),
        sa.CheckConstraint(
            "public_rate_limit IS NULL OR public_rate_limit BETWEEN 1 AND 100000",
            name=op.f("ck_data_routes_public_rate_limit"),
        ),
    )
    now = datetime.now(UTC)
    op.bulk_insert(
        routes,
        [
            {
                "id": OPEN_ROUTE_ID,
                "code": "open",
                "name": "默认路由",
                "preset": "pool",
                "has_status": True,
                "claimable": True,
                "editable": False,
                "methods": POOL_METHODS,
                "access": {"submit": "members", "claim": "members", "read": "members"},
                "public_rate_limit": None,
                "revision": 1,
                "creator_id": None,
                "created_at": now,
                "updated_at": now,
            }
        ],
    )

    op.add_column("data_types", sa.Column("route_id", PGUUID(as_uuid=True), nullable=True))
    op.execute(
        sa.text("UPDATE data_types SET route_id = :route").bindparams(route=OPEN_ROUTE_ID)
    )
    op.alter_column("data_types", "route_id", nullable=False)
    op.create_foreign_key(
        op.f("fk_data_types_route_id_data_routes"),
        "data_types",
        "data_routes",
        ["route_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    for column in ("submit_access", "claim_access"):
        op.drop_constraint(op.f(f"ck_data_type_settings_{column}"), "data_type_settings")
        op.alter_column(
            "data_type_settings", column, nullable=True, server_default=None
        )
        op.create_check_constraint(
            op.f(f"ck_data_type_settings_{column}"),
            "data_type_settings",
            f"{column} IS NULL OR {column} IN ('members','key','public')",
        )


def downgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    for column in ("submit_access", "claim_access"):
        op.drop_constraint(op.f(f"ck_data_type_settings_{column}"), "data_type_settings")
        op.execute(
            sa.text(f"UPDATE data_type_settings SET {column} = 'members' WHERE {column} IS NULL")
        )
        op.alter_column(
            "data_type_settings", column, nullable=False, server_default="members"
        )
        op.create_check_constraint(
            op.f(f"ck_data_type_settings_{column}"),
            "data_type_settings",
            f"{column} IN ('members','key','public')",
        )
    op.drop_constraint(op.f("fk_data_types_route_id_data_routes"), "data_types", type_="foreignkey")
    op.drop_column("data_types", "route_id")
    op.drop_table("data_routes")
