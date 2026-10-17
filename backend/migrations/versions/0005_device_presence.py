"""ADR-026 most recent observation; preserve facts and granted credential scopes."""

from uuid import UUID as PythonUUID

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0005_device_presence"
down_revision = "0004_device_foundation"
branch_labels = None
depends_on = None
metadata = sa.MetaData(
    naming_convention={
        "pk": "pk_%(table_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
    }
)
sa.Table("devices", metadata, sa.Column("id", UUID(as_uuid=True), primary_key=True))
device_presence = sa.Table(
    "device_presence",
    metadata,
    sa.Column(
        "device_id",
        UUID(as_uuid=True),
        sa.ForeignKey("devices.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column("auth_epoch", sa.BigInteger, nullable=False),
    sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("auth_epoch >= 1", name="auth_epoch"),
)
CODES = ("device.presence.read", "device.heartbeat")
IDS = (
    PythonUUID("d8192177-cad0-4faf-8c9d-000000000003"),
    PythonUUID("d8192177-cad0-4faf-8c9d-000000000004"),
)


def upgrade() -> None:
    device_presence.create(op.get_bind())
    table = sa.table(
        "permissions",
        sa.column("id", sa.UUID()),
        sa.column("code", sa.String()),
        sa.column("machine_allowed", sa.Boolean()),
    )
    op.bulk_insert(
        table,
        [
            dict(id=id, code=code, machine_allowed=code == "device.heartbeat")
            for id, code in zip(IDS, CODES, strict=True)
        ],
    )
    op.execute(
        sa.text("""INSERT INTO role_permissions (role_id, permission_id)
        SELECT r.id, p.id FROM roles r CROSS JOIN permissions p
        WHERE (r.code = 'super_admin' AND p.code IN ('device.presence.read','device.heartbeat'))
           OR (r.code = 'api_user' AND p.code = 'device.heartbeat')""")
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.scalar(sa.text("SHOW transaction_isolation")) != "read committed":
        raise RuntimeError("Device presence downgrade requires READ COMMITTED")
    # Every application binding/credential check reads devices before observation writes.
    bind.execute(sa.text("LOCK TABLE devices IN ACCESS EXCLUSIVE MODE"))
    bind.execute(sa.text("LOCK TABLE device_presence IN ACCESS EXCLUSIVE MODE"))
    bind.execute(
        sa.text("LOCK TABLE api_token_permissions, role_permissions, permissions IN SHARE MODE")
    )
    used = bind.scalar(
        sa.text("""SELECT EXISTS (SELECT 1 FROM device_presence)
        OR EXISTS (SELECT 1 FROM api_token_permissions t JOIN permissions p ON t.permission_id=p.id
            WHERE p.code IN ('device.presence.read','device.heartbeat'))
        OR EXISTS (SELECT 1 FROM role_permissions rp JOIN roles r ON r.id=rp.role_id
            JOIN permissions p ON p.id=rp.permission_id
            WHERE p.code IN ('device.presence.read','device.heartbeat') AND NOT
            ((r.code = 'super_admin' AND p.code IN ('device.presence.read','device.heartbeat'))
              OR (r.code = 'api_user' AND p.code = 'device.heartbeat')))""")
    )
    if used:
        raise RuntimeError("Device presence downgrade requires an unused feature")
    op.execute(
        sa.text(
            "DELETE FROM role_permissions WHERE permission_id IN "
            "(SELECT id FROM permissions WHERE code IN ('device.presence.read','device.heartbeat'))"
        )
    )
    op.execute(
        sa.text("DELETE FROM permissions WHERE code IN ('device.presence.read','device.heartbeat')")
    )
    device_presence.drop(bind)
