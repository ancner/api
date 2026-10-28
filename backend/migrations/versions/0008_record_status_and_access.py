"""ADR-042: record status, per-model claim rules, access keys; claims need no publication.

Frozen snapshot; no application mapping imports. Existing records are classified once:
claimed -> used, published and unclaimed -> unused, everything else (never published or
withdrawn) -> disabled, so nothing that was not claimable before becomes claimable.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0008_record_status_and_access"
down_revision = "0007_token_vault"
branch_labels = None
depends_on = None

metadata = sa.MetaData(
    naming_convention={
        "pk": "pk_%(table_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
    }
)
for parent in ("users", "data_types", "data_records", "api_tokens"):
    sa.Table(parent, metadata, sa.Column("id", UUID(as_uuid=True), primary_key=True))

data_record_states = sa.Table(
    "data_record_states",
    metadata,
    sa.Column(
        "record_id",
        UUID(as_uuid=True),
        sa.ForeignKey("data_records.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column(
        "type_id",
        UUID(as_uuid=True),
        sa.ForeignKey("data_types.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("status", sa.String(9), nullable=False),
    sa.Column("claim_count", sa.Integer, nullable=False, server_default="0"),
    sa.Column("last_claimed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "updated_by",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    sa.CheckConstraint("status IN ('unused','used','disabled','succeeded')", name="status"),
    sa.CheckConstraint("claim_count >= 0", name="claim_count"),
    sa.Index("ix_data_record_states_pick", "type_id", "status", "created_at", "record_id"),
)

data_type_settings = sa.Table(
    "data_type_settings",
    metadata,
    sa.Column(
        "type_id",
        UUID(as_uuid=True),
        sa.ForeignKey("data_types.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column("allow_repeat_claim", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("default_order", sa.String(8), nullable=False, server_default="fifo"),
    sa.Column("submit_access", sa.String(8), nullable=False, server_default="members"),
    sa.Column("claim_access", sa.String(8), nullable=False, server_default="members"),
    sa.Column("public_rate_limit", sa.Integer, nullable=True),
    sa.Column(
        "public_user_id",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("default_order IN ('fifo','lifo','random')", name="default_order"),
    sa.CheckConstraint("submit_access IN ('members','key','public')", name="submit_access"),
    sa.CheckConstraint("claim_access IN ('members','key','public')", name="claim_access"),
    sa.CheckConstraint(
        "public_rate_limit IS NULL OR public_rate_limit BETWEEN 1 AND 100000",
        name="public_rate_limit",
    ),
)

data_access_keys = sa.Table(
    "data_access_keys",
    metadata,
    sa.Column(
        "token_id",
        UUID(as_uuid=True),
        sa.ForeignKey("api_tokens.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column(
        "type_id",
        UUID(as_uuid=True),
        sa.ForeignKey("data_types.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column(
        "user_id",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    ),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Index("ix_data_access_keys_type_id", "type_id"),
)
NEW_TABLES = (data_record_states, data_type_settings, data_access_keys)


def upgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    bind = op.get_bind()
    for table in NEW_TABLES:
        table.create(bind)
    op.execute(
        sa.text("""INSERT INTO data_record_states
        (record_id, type_id, status, claim_count, last_claimed_at, created_at, updated_at)
        SELECT r.id, r.type_id,
          CASE
            WHEN EXISTS (SELECT 1 FROM data_claim_requests c WHERE c.record_id = r.id) THEN 'used'
            WHEN EXISTS (SELECT 1 FROM data_publications p
                         WHERE p.record_id = r.id AND p.status = 'published') THEN 'unused'
            ELSE 'disabled'
          END,
          (SELECT count(*) FROM data_claim_requests c WHERE c.record_id = r.id),
          (SELECT max(c.created_at) FROM data_claim_requests c WHERE c.record_id = r.id),
          r.created_at, now()
        FROM data_records r""")
    )
    # A claim is no longer tied to a publication, and a record may be claimed repeatedly
    # when its model allows it (single-claim safety is the atomic status transition).
    op.drop_constraint(op.f("uq_data_claim_requests_record"), "data_claim_requests", type_="unique")
    op.drop_constraint(
        op.f("fk_data_claim_requests_record_id_data_publications"),
        "data_claim_requests",
        type_="foreignkey",
    )
    op.create_foreign_key(
        op.f("fk_data_claim_requests_record_id_data_records"),
        "data_claim_requests",
        "data_records",
        ["record_id", "requested_type_id"],
        ["id", "type_id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_data_claim_requests_record_id", "data_claim_requests", ["record_id"])


def downgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    op.drop_index("ix_data_claim_requests_record_id", table_name="data_claim_requests")
    op.drop_constraint(
        op.f("fk_data_claim_requests_record_id_data_records"),
        "data_claim_requests",
        type_="foreignkey",
    )
    # Fails (by design) if a record was claimed more than once or never published.
    op.create_foreign_key(
        op.f("fk_data_claim_requests_record_id_data_publications"),
        "data_claim_requests",
        "data_publications",
        ["record_id", "requested_type_id"],
        ["record_id", "type_id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        op.f("uq_data_claim_requests_record"), "data_claim_requests", ["record_id"]
    )
    for table in reversed(NEW_TABLES):
        table.drop(op.get_bind())
