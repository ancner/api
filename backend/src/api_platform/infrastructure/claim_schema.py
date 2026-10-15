"""ADR-023 mappings. Only explicit migration 0003 creates these tables."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from api_platform.infrastructure.identity_schema import metadata

data_publications = sa.Table(
    "data_publications",
    metadata,
    sa.Column("record_id", UUID(as_uuid=True), primary_key=True),
    sa.Column("type_id", UUID(as_uuid=True), nullable=False),
    sa.Column("distribution_fingerprint", sa.LargeBinary(), nullable=False),
    sa.Column("identity_version", sa.String(16), nullable=False),
    sa.Column("status", sa.String(9), nullable=False),
    sa.Column("revision", sa.Integer(), nullable=False),
    sa.Column(
        "creator_id",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column(
        "last_actor_id",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("withdrawn_at", sa.DateTime(timezone=True)),
    sa.ForeignKeyConstraint(
        ["record_id", "type_id"], ["data_records.id", "data_records.type_id"], ondelete="RESTRICT"
    ),
    sa.UniqueConstraint("record_id", "type_id", name="uq_data_publications_record_type"),
    sa.UniqueConstraint(
        "type_id", "distribution_fingerprint", name="uq_data_publications_identity"
    ),
    sa.CheckConstraint("octet_length(distribution_fingerprint) = 32", name="fingerprint_length"),
    sa.CheckConstraint("identity_version = 'claim-jcs-1'", name="identity_version"),
    sa.CheckConstraint("revision BETWEEN 1 AND 2147483647", name="revision"),
    sa.CheckConstraint("updated_at >= created_at", name="time_order"),
    sa.CheckConstraint(
        "(status = 'published' AND withdrawn_at IS NULL) OR "
        "(status = 'withdrawn' AND withdrawn_at IS NOT NULL AND withdrawn_at = updated_at)",
        name="lifecycle",
    ),
    sa.Index(
        "ix_data_publications_type_status_created_record",
        "type_id",
        "status",
        "created_at",
        "record_id",
    ),
)

data_claim_requests = sa.Table(
    "data_claim_requests",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "subject_id",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("request_id", UUID(as_uuid=True), nullable=False),
    sa.Column(
        "requested_type_id",
        UUID(as_uuid=True),
        sa.ForeignKey("data_types.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("record_id", UUID(as_uuid=True)),
    sa.Column("outcome", sa.String(12), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["record_id", "requested_type_id"],
        ["data_publications.record_id", "data_publications.type_id"],
        ondelete="RESTRICT",
    ),
    sa.UniqueConstraint("subject_id", "request_id", name="uq_data_claim_requests_subject_request"),
    sa.UniqueConstraint("record_id", name="uq_data_claim_requests_record"),
    sa.CheckConstraint(
        "(outcome = 'allocated' AND record_id IS NOT NULL) OR "
        "(outcome = 'no_candidate' AND record_id IS NULL)",
        name="outcome",
    ),
    sa.Index("ix_data_claim_requests_subject_created_id", "subject_id", "created_at", "id"),
)
