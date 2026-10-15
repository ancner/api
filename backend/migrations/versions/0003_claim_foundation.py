"""Frozen ADR-023 claim foundation; no application mapping imports."""

from uuid import UUID as PythonUUID

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0003_claim_foundation"
down_revision = "0002_data_foundation"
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
# Frozen references only; these tables are not created by this revision.
sa.Table("users", metadata, sa.Column("id", UUID(as_uuid=True), primary_key=True))
sa.Table("data_types", metadata, sa.Column("id", UUID(as_uuid=True), primary_key=True))
sa.Table(
    "data_records",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("type_id", UUID(as_uuid=True), nullable=False),
    sa.UniqueConstraint("id", "type_id", name="uq_data_records_id_type"),
)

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

CODES = ("data.publish.manage", "data.claim", "data.claim.read", "data.claim.payload.read")
IDS = tuple(PythonUUID(f"904b0082-2721-4dc4-a9b1-{index:012d}") for index in range(1, 5))


def upgrade() -> None:
    bind = op.get_bind()
    op.create_unique_constraint("uq_data_records_id_type", "data_records", ["id", "type_id"])
    data_publications.create(bind)
    data_claim_requests.create(bind)
    permission_table = sa.table(
        "permissions",
        sa.column("id", sa.UUID()),
        sa.column("code", sa.String()),
        sa.column("machine_allowed", sa.Boolean()),
    )
    op.bulk_insert(
        permission_table,
        [
            dict(id=id, code=code, machine_allowed=code != "data.publish.manage")
            for id, code in zip(IDS, CODES, strict=True)
        ],
    )
    op.execute(
        sa.text("""INSERT INTO role_permissions (role_id, permission_id)
        SELECT r.id, p.id FROM roles r CROSS JOIN permissions p
        WHERE p.code IN ('data.publish.manage','data.claim',
            'data.claim.read','data.claim.payload.read')
        AND (r.code = 'super_admin' OR p.code != 'data.publish.manage')""")
    )


def downgrade() -> None:
    bind = op.get_bind()
    used = bind.scalar(
        sa.text("""SELECT EXISTS (SELECT 1 FROM data_publications)
        OR EXISTS (SELECT 1 FROM data_claim_requests)
        OR EXISTS (SELECT 1 FROM security_audit_events
            WHERE action LIKE 'data.claim%' OR action LIKE 'data.publish.%')
        OR EXISTS (SELECT 1 FROM api_token_permissions t JOIN permissions p
            ON t.permission_id = p.id WHERE p.code IN
            ('data.publish.manage','data.claim','data.claim.read','data.claim.payload.read'))""")
    )
    if used:
        raise RuntimeError("Claim foundation downgrade requires an unused feature")
    op.execute(
        sa.text("""DELETE FROM role_permissions WHERE permission_id IN
        (SELECT id FROM permissions WHERE code IN
        ('data.publish.manage','data.claim','data.claim.read','data.claim.payload.read'))""")
    )
    op.execute(
        sa.text("""DELETE FROM permissions WHERE code IN
        ('data.publish.manage','data.claim','data.claim.read','data.claim.payload.read')""")
    )
    data_claim_requests.drop(bind)
    data_publications.drop(bind)
    op.drop_constraint("uq_data_records_id_type", "data_records", type_="unique")
