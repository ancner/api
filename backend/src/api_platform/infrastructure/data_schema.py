"""Data-platform Core mappings; creation is exclusively owned by migration 0002."""

import uuid as uuidlib

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

from api_platform.infrastructure.identity_schema import metadata

data_key_bindings = sa.Table(
    "data_key_bindings",
    metadata,
    sa.Column("purpose", sa.String(16), primary_key=True),
    sa.Column("key_id", sa.String(64), primary_key=True),
    sa.Column("verification_digest", sa.LargeBinary(), nullable=False, unique=True),
    sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("purpose IN ('encryption','dedup','task_encryption')", name="purpose"),
    sa.CheckConstraint("key_id ~ '^[A-Za-z0-9_-]{1,64}$'", name="key_id"),
    sa.CheckConstraint("octet_length(verification_digest) = 32", name="digest_length"),
)

# Fixed id of the built-in route that every pre-routes model belongs to.
OPEN_ROUTE_ID = uuidlib.UUID("5e1d5a9c-7a4b-4c1e-9a52-0a0e0000a001")

data_routes = sa.Table(
    "data_routes",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("code", sa.String(32), nullable=False, unique=True),
    sa.Column("name", sa.String(100), nullable=False),
    sa.Column("preset", sa.String(16), nullable=False),
    sa.Column("has_status", sa.Boolean, nullable=False),
    sa.Column("claimable", sa.Boolean, nullable=False),
    sa.Column("editable", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("methods", JSONB, nullable=False),
    sa.Column("access", JSONB, nullable=False),
    sa.Column("public_rate_limit", sa.Integer, nullable=True),
    # Names for the four fixed record states (NULL = defaults) and the claim lease in seconds.
    sa.Column("states", JSONB, nullable=True),
    sa.Column("lease_seconds", sa.Integer, nullable=True),
    sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
    sa.Column("creator_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT")),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("code ~ '^[a-z][a-z0-9_-]{2,31}$'", name="code"),
    sa.CheckConstraint("length(name) BETWEEN 1 AND 100", name="name"),
    sa.CheckConstraint("NOT claimable OR has_status", name="claimable_needs_status"),
    sa.CheckConstraint("jsonb_typeof(methods) = 'array'", name="methods"),
    sa.CheckConstraint("jsonb_typeof(access) = 'object'", name="access"),
    sa.CheckConstraint("states IS NULL OR jsonb_typeof(states) = 'object'", name="states"),
    sa.CheckConstraint(
        "lease_seconds IS NULL OR lease_seconds BETWEEN 10 AND 604800", name="lease_seconds"
    ),
    sa.CheckConstraint(
        "public_rate_limit IS NULL OR public_rate_limit BETWEEN 1 AND 100000",
        name="public_rate_limit",
    ),
)

data_types = sa.Table(
    "data_types",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("code", sa.String(64), nullable=False, unique=True),
    sa.Column("name", sa.String(100), nullable=False),
    sa.Column("status", sa.String(8), nullable=False),
    sa.Column("revision", sa.Integer(), nullable=False),
    sa.Column("frozen_at", sa.DateTime(timezone=True)),
    # Per-model auto-increment record numbers (ADR-046 A): first number and next free number.
    sa.Column(
        "route_id",
        UUID(as_uuid=True),
        sa.ForeignKey("data_routes.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("seq_start", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("next_seq", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("definition", JSONB, nullable=False),
    sa.Column("canonical_version", sa.String(16), nullable=False),
    sa.Column("dedup_purpose", sa.String(16), nullable=False),
    sa.Column("dedup_key_id", sa.String(64)),
    sa.Column(
        "creator_id",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["dedup_purpose", "dedup_key_id"],
        ["data_key_bindings.purpose", "data_key_bindings.key_id"],
        ondelete="RESTRICT",
    ),
    sa.CheckConstraint("code ~ '^[a-z][a-z0-9_-]{2,63}$'", name="code"),
    sa.CheckConstraint("length(name) BETWEEN 1 AND 100", name="name"),
    sa.CheckConstraint("revision >= 1", name="revision"),
    sa.CheckConstraint("seq_start >= 1 AND next_seq >= seq_start", name="seq"),
    sa.CheckConstraint("jsonb_typeof(definition) = 'object'", name="definition"),
    sa.CheckConstraint("canonical_version = 'jcs-1'", name="canonical_version"),
    sa.CheckConstraint("dedup_purpose = 'dedup'", name="dedup_purpose"),
    sa.CheckConstraint(
        "(status = 'draft' AND frozen_at IS NULL AND dedup_key_id IS NULL) OR "
        "(status IN ('active','paused') AND frozen_at IS NOT NULL AND dedup_key_id IS NOT NULL)",
        name="lifecycle",
    ),
    sa.Index("ix_data_types_created_id", "created_at", "id"),
)

data_records = sa.Table(
    "data_records",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "type_id",
        UUID(as_uuid=True),
        sa.ForeignKey("data_types.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column(
        "owner_id",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("submission_id", UUID(as_uuid=True), nullable=False),
    sa.Column("seq", sa.BigInteger, nullable=False),
    # Records are replaced in place only on routes that are editable (ADR-047 R2).
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column("fingerprint", sa.LargeBinary(), nullable=False),
    sa.Column("encryption_purpose", sa.String(16), nullable=False),
    sa.Column("encryption_key_id", sa.String(64), nullable=False),
    sa.Column("nonce", sa.LargeBinary(), nullable=False),
    sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
    sa.Column("payload_format", sa.String(16), nullable=False),
    sa.Column("projection", JSONB, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["encryption_purpose", "encryption_key_id"],
        ["data_key_bindings.purpose", "data_key_bindings.key_id"],
        ondelete="RESTRICT",
    ),
    sa.UniqueConstraint("owner_id", "submission_id", name="uq_data_records_submission"),
    sa.UniqueConstraint("id", "type_id", name="uq_data_records_id_type"),
    sa.UniqueConstraint("type_id", "seq", name="uq_data_records_type_seq"),
    sa.CheckConstraint("seq >= 1", name="seq"),
    sa.CheckConstraint("version >= 1", name="version"),
    sa.UniqueConstraint("type_id", "fingerprint", name="uq_data_records_fingerprint"),
    sa.UniqueConstraint("encryption_key_id", "nonce", name="uq_data_records_nonce"),
    sa.CheckConstraint("octet_length(fingerprint) = 32", name="fingerprint_length"),
    sa.CheckConstraint("encryption_purpose = 'encryption'", name="encryption_purpose"),
    sa.CheckConstraint("octet_length(nonce) = 12", name="nonce_length"),
    sa.CheckConstraint("octet_length(ciphertext) BETWEEN 16 AND 65552", name="ciphertext_length"),
    sa.CheckConstraint("payload_format = 'aes256gcm-1'", name="payload_format"),
    sa.CheckConstraint("jsonb_typeof(projection) = 'object'", name="projection"),
    sa.Index("ix_data_records_owner_created_id", "owner_id", "created_at", "id"),
    sa.Index("ix_data_records_type_created_id", "type_id", "created_at", "id"),
    sa.Index("ix_data_records_created_id", "created_at", "id"),
)
