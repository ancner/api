"""Data-platform Core mappings; creation is exclusively owned by migration 0002."""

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

data_types = sa.Table(
    "data_types",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("code", sa.String(64), nullable=False, unique=True),
    sa.Column("name", sa.String(100), nullable=False),
    sa.Column("status", sa.String(8), nullable=False),
    sa.Column("revision", sa.Integer(), nullable=False),
    sa.Column("frozen_at", sa.DateTime(timezone=True)),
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
