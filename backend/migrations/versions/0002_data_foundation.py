"""Frozen ADR-022 data foundation. No application metadata imports."""

from uuid import UUID as PythonUUID

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0002_data_foundation"
down_revision = "0001_identity"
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
# Frozen reference only. Never creates or modifies the identity users table.
sa.Table("users", metadata, sa.Column("id", UUID(as_uuid=True), primary_key=True))

data_key_bindings = sa.Table(
    "data_key_bindings",
    metadata,
    sa.Column("purpose", sa.String(16), primary_key=True),
    sa.Column("key_id", sa.String(64), primary_key=True),
    sa.Column("verification_digest", sa.LargeBinary(), nullable=False, unique=True),
    sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("purpose IN ('encryption','dedup')", name="purpose"),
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


CODES = ("data.type.read", "data.type.manage", "data.submit", "data.read", "data.payload.read")
IDS = tuple(PythonUUID(f"2e9ec162-e2ca-4c14-a99a-{index:012d}") for index in range(1, 6))


def upgrade() -> None:
    bind = op.get_bind()
    for table in (data_key_bindings, data_types, data_records):
        table.create(bind)
    op.execute("""CREATE FUNCTION reject_data_binding_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'Immutable data key binding'; END $$""")
    op.execute("""CREATE TRIGGER data_binding_immutable BEFORE UPDATE OR DELETE
        ON data_key_bindings FOR EACH ROW EXECUTE FUNCTION reject_data_binding_mutation()""")
    permissions = sa.table(
        "permissions",
        sa.column("id", sa.UUID()),
        sa.column("code", sa.String()),
        sa.column("machine_allowed", sa.Boolean()),
    )
    op.bulk_insert(
        permissions,
        [
            dict(id=id, code=code, machine_allowed=code != "data.type.manage")
            for id, code in zip(IDS, CODES, strict=True)
        ],
    )
    # Existing token scope rows are deliberately untouched.
    op.execute(
        sa.text("""INSERT INTO role_permissions (role_id, permission_id)
        SELECT r.id, p.id FROM roles r CROSS JOIN permissions p
        WHERE p.code IN ('data.type.read','data.type.manage','data.submit',
            'data.read','data.payload.read')
        AND (r.code = 'super_admin' OR p.code != 'data.type.manage')""")
    )


def downgrade() -> None:
    bind = op.get_bind()
    # Refuse even draft definitions, or scope grants: never delete feature history.
    used = bind.scalar(
        sa.text("""SELECT EXISTS (SELECT 1 FROM data_types)
        OR EXISTS (SELECT 1 FROM data_records)
        OR EXISTS (SELECT 1 FROM api_token_permissions t JOIN permissions p
            ON t.permission_id = p.id WHERE p.code IN ('data.type.read','data.type.manage',
                'data.submit','data.read','data.payload.read'))""")
    )
    if used:
        raise RuntimeError("Data foundation downgrade requires an unused feature")
    op.execute(
        sa.text("""DELETE FROM role_permissions WHERE permission_id IN
        (SELECT id FROM permissions WHERE code IN ('data.type.read','data.type.manage',
            'data.submit','data.read','data.payload.read'))""")
    )
    op.execute(
        sa.text("""DELETE FROM permissions WHERE code IN ('data.type.read',
        'data.type.manage','data.submit','data.read','data.payload.read')""")
    )
    data_records.drop(bind)
    data_types.drop(bind)
    op.execute("DROP TRIGGER data_binding_immutable ON data_key_bindings")
    op.execute("DROP FUNCTION reject_data_binding_mutation()")
    data_key_bindings.drop(bind)
