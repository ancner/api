"""ADR-042 mappings. Only explicit migration 0008 creates these tables.

Records stay immutable; their changing lifecycle lives in ``data_record_states``.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

from api_platform.infrastructure.identity_schema import metadata

STATUSES = ("unused", "used", "disabled", "succeeded")
ORDERS = ("fifo", "lifo", "random")
ACCESS_MODES = ("members", "key", "public")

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
    # Copy of the record's creation time so claim ordering is a single-index scan.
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
    sa.Index(
        "ix_data_record_states_pick",
        "type_id",
        "status",
        "created_at",
        "record_id",
    ),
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
    # NULL = inherit the route's setting for that group (ADR-047).
    sa.Column("submit_access", sa.String(8), nullable=True),
    sa.Column("claim_access", sa.String(8), nullable=True),
    # Requests per minute per client address for public access; NULL means unlimited.
    sa.Column("public_rate_limit", sa.Integer, nullable=True),
    # Who may call each method of this model: {method: members|key|public} (ADR-047).
    sa.Column("method_access", JSONB, nullable=True),
    # Open request fields and limit rules built on them (ADR-048).
    sa.Column("open_fields", JSONB, nullable=True),
    sa.Column("rate_rules", JSONB, nullable=True),
    # Shared owner/claimant principal for anonymous (public) access; created on first use.
    sa.Column(
        "public_user_id",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("default_order IN ('fifo','lifo','random')", name="default_order"),
    sa.CheckConstraint(
        "submit_access IS NULL OR submit_access IN ('members','key','public')",
        name="submit_access",
    ),
    sa.CheckConstraint(
        "claim_access IS NULL OR claim_access IN ('members','key','public')",
        name="claim_access",
    ),
    sa.CheckConstraint(
        "public_rate_limit IS NULL OR public_rate_limit BETWEEN 1 AND 100000",
        name="public_rate_limit",
    ),
    sa.CheckConstraint(
        "method_access IS NULL OR jsonb_typeof(method_access) = 'object'", name="method_access"
    ),
    sa.CheckConstraint(
        "open_fields IS NULL OR jsonb_typeof(open_fields) = 'array'", name="open_fields"
    ),
    sa.CheckConstraint(
        "rate_rules IS NULL OR jsonb_typeof(rate_rules) = 'array'", name="rate_rules"
    ),
)

# A model access key is an API token of a dedicated machine principal, bound to one model.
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
