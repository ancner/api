"""Frozen ADR-025 device foundation; binding and history are never silently discarded."""

from uuid import UUID as PythonUUID

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0004_device_foundation"
down_revision = "0003_claim_foundation"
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
sa.Table("users", metadata, sa.Column("id", UUID(as_uuid=True), primary_key=True))
devices = sa.Table(
    "devices",
    metadata,
    sa.Column(
        "id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    ),
    sa.Column("code", sa.String(64), nullable=False, unique=True),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column(
        "created_by",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint(
        "code ~ '^[a-z][a-z0-9_]{2,63}$' AND octet_length(code) = length(code)", name="code"
    ),
    sa.CheckConstraint("revision BETWEEN 1 AND 2147483647", name="revision"),
    sa.Index("ix_devices_created_id", "created_at", "id"),
)
CODES = ("device.read", "device.manage")
IDS = (
    PythonUUID("d8192177-cad0-4faf-8c9d-000000000001"),
    PythonUUID("d8192177-cad0-4faf-8c9d-000000000002"),
)


def upgrade() -> None:
    bind = op.get_bind()
    devices.create(bind)
    permission_table = sa.table(
        "permissions",
        sa.column("id", sa.UUID()),
        sa.column("code", sa.String()),
        sa.column("machine_allowed", sa.Boolean()),
    )
    op.bulk_insert(
        permission_table,
        [
            dict(id=id, code=code, machine_allowed=False)
            for id, code in zip(IDS, CODES, strict=True)
        ],
    )
    op.execute(
        sa.text("""INSERT INTO role_permissions (role_id, permission_id)
        SELECT r.id, p.id FROM roles r CROSS JOIN permissions p
        WHERE r.code = 'super_admin' AND p.code IN ('device.read','device.manage')""")
    )


def downgrade() -> None:
    bind = op.get_bind()
    # Alembic has already read its version table: reject a retained old snapshot.
    if bind.scalar(sa.text("SHOW transaction_isolation")) != "read committed":
        raise RuntimeError("Device foundation downgrade requires READ COMMITTED")
    # Serialize the emptiness check with every binding reader/writer and the DROP.
    # An in-flight creator must commit/roll back before we decide this is unused.
    bind.execute(sa.text("LOCK TABLE devices IN ACCESS EXCLUSIVE MODE"))
    used = bind.scalar(
        sa.text("""SELECT EXISTS (SELECT 1 FROM devices)
        OR EXISTS (SELECT 1 FROM security_audit_events WHERE action LIKE 'device.%')
        OR EXISTS (SELECT 1 FROM api_token_permissions t JOIN permissions p ON t.permission_id=p.id
            WHERE p.code IN ('device.read','device.manage'))
        OR EXISTS (SELECT 1 FROM role_permissions rp JOIN roles r ON r.id=rp.role_id
            JOIN permissions p ON p.id=rp.permission_id
            WHERE p.code IN ('device.read','device.manage') AND r.code <> 'super_admin')""")
    )
    if used:
        raise RuntimeError("Device foundation downgrade requires an unused feature")
    op.execute(
        sa.text(
            "DELETE FROM role_permissions WHERE permission_id IN "
            "(SELECT id FROM permissions WHERE code IN ('device.read','device.manage'))"
        )
    )
    op.execute(sa.text("DELETE FROM permissions WHERE code IN ('device.read','device.manage')"))
    devices.drop(bind)
