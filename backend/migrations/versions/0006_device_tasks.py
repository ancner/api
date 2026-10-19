"""ADR-027 immutable migration snapshot; no imports from application mappings."""

from uuid import UUID as PythonUUID

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0006_device_tasks"
down_revision = "0005_device_presence"
branch_labels = None
depends_on = None
metadata = sa.MetaData(
    naming_convention={
        "pk": "pk_%(table_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
    }
)
for parent in ("devices", "users"):
    sa.Table(parent, metadata, sa.Column("id", UUID(as_uuid=True), primary_key=True))
sa.Table(
    "data_key_bindings",
    metadata,
    sa.Column("purpose", sa.String(16), primary_key=True),
    sa.Column("key_id", sa.String(64), primary_key=True),
)


def build_task_tables(target: sa.MetaData) -> tuple[sa.Table, sa.Table, sa.Table]:
    tasks = sa.Table(
        "device_tasks",
        target,
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "device_id",
            UUID(as_uuid=True),
            sa.ForeignKey("devices.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_by",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("task_type", sa.String(64), nullable=False),
        sa.Column("task_version", sa.Integer, nullable=False),
        sa.Column("timeout_seconds", sa.Integer, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
        sa.Column("status", sa.String(10), nullable=False, server_default="queued"),
        sa.Column("review_required", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivery_id", UUID(as_uuid=True), unique=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
        sa.Column("delivery_epoch", sa.BigInteger),
        sa.Column("instance_id", UUID(as_uuid=True)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("report_id", UUID(as_uuid=True)),
        sa.Column("report_outcome", sa.String(9)),
        sa.Column("reported_at", sa.DateTime(timezone=True)),
        sa.Column("terminal_at", sa.DateTime(timezone=True)),
        sa.Column(
            "reconciled_by", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT")
        ),
        sa.Column("resolution", sa.String(24)),
        sa.Column("input_kind", sa.String(16), nullable=False, server_default="input"),
        sa.Column("result_kind", sa.String(16)),
        sa.Column("reconciliation_kind", sa.String(16)),
        sa.UniqueConstraint(
            "id", "device_id", "delivery_id", name="uq_device_tasks_delivery_owner"
        ),
        sa.UniqueConstraint("device_id", "instance_id", name="uq_device_tasks_instance"),
        sa.UniqueConstraint("device_id", "report_id", name="uq_device_tasks_report"),
        sa.CheckConstraint(
            "task_type ~ '^[a-z][a-z0-9_-]{2,63}$' AND octet_length(task_type)=length(task_type)",
            name="type",
        ),
        sa.CheckConstraint(
            (
                "task_version >= 1 AND timeout_seconds BETWEEN 30 AND 86400 AND "
                "revision BETWEEN 1 AND 2147483647"
            ),
            name="bounds",
        ),
        sa.CheckConstraint("input_kind = 'input'", name="input_kind"),
        sa.CheckConstraint(
            (
                "(delivery_id IS NULL AND delivered_at IS NULL AND delivery_epoch IS "
                "NULL) OR (delivery_id IS NOT NULL AND delivered_at IS NOT NULL AND "
                "delivery_epoch IS NOT NULL AND delivery_epoch >= 1)"
            ),
            name="delivery_pair",
        ),
        sa.CheckConstraint("(instance_id IS NULL) = (started_at IS NULL)", name="instance_pair"),
        sa.CheckConstraint(
            (
                "(report_id IS NULL AND report_outcome IS NULL AND reported_at IS NULL "
                "AND result_kind IS NULL) OR (report_id IS NOT NULL AND report_outcome "
                "IS NOT NULL AND report_outcome IN ('succeeded','failed','rejected') "
                "AND reported_at IS NOT NULL AND result_kind IS NOT NULL AND "
                "result_kind = 'result')"
            ),
            name="report_pair",
        ),
        sa.CheckConstraint(
            (
                "report_id IS NULL OR (report_outcome = 'rejected' AND instance_id IS "
                "NULL) OR (report_outcome IN ('succeeded','failed') AND instance_id IS "
                "NOT NULL)"
            ),
            name="report_instance",
        ),
        sa.CheckConstraint(
            (
                "(status='reconciled' AND reconciled_by IS NOT NULL AND resolution IS "
                "NOT NULL AND resolution IN "
                "('confirmed_success','confirmed_failure','stopped_unknown') AND "
                "reconciliation_kind IS NOT NULL AND "
                "reconciliation_kind='reconciliation') OR (status<>'reconciled' AND "
                "reconciled_by IS NULL AND resolution IS NULL AND reconciliation_kind "
                "IS NULL)"
            ),
            name="reconciliation_pair",
        ),
        sa.CheckConstraint(
            (
                "\n        (status='queued' AND delivery_id IS NULL AND instance_id IS "
                "NULL AND report_id IS NULL AND terminal_at IS NULL AND NOT "
                "review_required)\n        OR (status='cancelled' AND delivery_id IS "
                "NULL AND instance_id IS NULL AND report_id IS NULL AND terminal_at IS "
                "NOT NULL AND NOT review_required)\n        OR (status='delivered' AND "
                "delivery_id IS NOT NULL AND instance_id IS NULL AND terminal_at IS "
                "NULL AND (report_id IS NULL OR review_required))\n        OR "
                "(status='running' AND delivery_id IS NOT NULL AND instance_id IS NOT "
                "NULL AND terminal_at IS NULL AND (report_id IS NULL OR "
                "review_required))\n        OR (status='succeeded' AND delivery_id IS "
                "NOT NULL AND report_id IS NOT NULL AND report_outcome='succeeded' AND "
                "terminal_at IS NOT NULL AND NOT review_required)\n        OR "
                "(status='failed' AND delivery_id IS NOT NULL AND report_id IS NOT NULL"
                " AND report_outcome IN ('failed','rejected') AND terminal_at IS NOT "
                "NULL AND NOT review_required)\n        OR (status='reconciled' AND "
                "delivery_id IS NOT NULL AND terminal_at IS NOT NULL)\n        "
            ),
            name="lifecycle",
        ),
        sa.CheckConstraint(
            (
                "created_at <= updated_at\n        AND (delivered_at IS NULL OR "
                "delivered_at BETWEEN created_at AND updated_at)\n        AND "
                "(started_at IS NULL OR (delivered_at IS NOT NULL AND started_at "
                "BETWEEN delivered_at AND updated_at))\n        AND (reported_at IS NULL"
                " OR (delivered_at IS NOT NULL AND reported_at BETWEEN delivered_at AND"
                " updated_at AND (started_at IS NULL OR reported_at >= started_at)))"
                "\n        AND (terminal_at IS NULL OR terminal_at=updated_at)"
            ),
            name="time_order",
        ),
        sa.Index(
            "uq_device_tasks_inflight",
            "device_id",
            unique=True,
            postgresql_where=sa.text("status IN ('delivered','running')"),
        ),
        sa.Index("ix_device_tasks_device_created_id", "device_id", "created_at", "id"),
        sa.Index(
            "ix_device_tasks_device_status_created_id", "device_id", "status", "created_at", "id"
        ),
    )
    payloads = sa.Table(
        "device_task_payloads",
        target,
        sa.Column(
            "task_id",
            UUID(as_uuid=True),
            sa.ForeignKey("device_tasks.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("key_purpose", sa.String(16), nullable=False),
        sa.Column("key_id", sa.String(64), nullable=False),
        sa.Column("nonce", sa.LargeBinary, nullable=False),
        sa.Column("ciphertext", sa.LargeBinary, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["key_purpose", "key_id"],
            ["data_key_bindings.purpose", "data_key_bindings.key_id"],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("key_id", "nonce", name="uq_device_task_payloads_nonce"),
        sa.CheckConstraint("kind IN ('input','result','reconciliation')", name="kind"),
        sa.CheckConstraint("key_purpose='task_encryption'", name="purpose"),
        sa.CheckConstraint(
            "octet_length(nonce)=12 AND octet_length(ciphertext) BETWEEN 16 AND 8208", name="bounds"
        ),
    )
    for column, label in [
        ("input_kind", "input"),
        ("result_kind", "result"),
        ("reconciliation_kind", "reconciliation"),
    ]:
        tasks.append_constraint(
            sa.ForeignKeyConstraint(
                ["id", column],
                ["device_task_payloads.task_id", "device_task_payloads.kind"],
                name=f"fk_device_tasks_{label}_payload",
                ondelete="NO ACTION",
                deferrable=True,
                initially="DEFERRED",
                use_alter=True,
            )
        )
    pulls = sa.Table(
        "device_task_pull_requests",
        target,
        sa.Column(
            "device_id",
            UUID(as_uuid=True),
            sa.ForeignKey("devices.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("pull_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("task_id", UUID(as_uuid=True)),
        sa.Column("delivery_id", UUID(as_uuid=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["task_id", "device_id", "delivery_id"],
            ["device_tasks.id", "device_tasks.device_id", "device_tasks.delivery_id"],
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            (
                "(outcome='no_task' AND task_id IS NULL AND delivery_id IS NULL) OR "
                "(outcome IN ('delivered','existing','review_required') AND task_id IS "
                "NOT NULL AND delivery_id IS NOT NULL)"
            ),
            name="outcome",
        ),
    )
    return tasks, payloads, pulls


TASK_TABLES = build_task_tables(metadata)
CODES = (
    "task.read",
    "task.manage",
    "task.reconcile",
    "task.payload.read",
    "task.pull",
    "task.execute",
)
IDS = tuple(PythonUUID(f"d8192177-cad0-4faf-8c9d-{index:012x}") for index in range(5, 11))


def upgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    op.drop_constraint(op.f("ck_data_key_bindings_purpose"), "data_key_bindings", type_="check")
    op.create_check_constraint(
        op.f("ck_data_key_bindings_purpose"),
        "data_key_bindings",
        "purpose IN ('encryption','dedup','task_encryption')",
    )
    metadata.create_all(op.get_bind(), tables=list(TASK_TABLES))
    table = sa.table(
        "permissions",
        sa.column("id", sa.UUID()),
        sa.column("code", sa.String()),
        sa.column("machine_allowed", sa.Boolean()),
    )
    op.bulk_insert(
        table,
        [
            dict(id=id, code=code, machine_allowed=code not in {"task.manage", "task.reconcile"})
            for id, code in zip(IDS, CODES, strict=True)
        ],
    )
    op.execute(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id)\n        SELECT "
            "r.id, p.id FROM roles r CROSS JOIN permissions p\n        WHERE "
            "(r.code='super_admin' AND p.code IN\n            ('task.read','task.man"
            "age','task.reconcile','task.payload.read','task.pull','task.execute'))"
            "\n        OR (r.code='api_user' AND p.code IN "
            "('task.read','task.payload.read','task.pull','task.execute'))"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.scalar(sa.text("SHOW transaction_isolation")) != "read committed":
        raise RuntimeError("Device task downgrade requires READ COMMITTED")
    bind.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    bind.execute(sa.text("LOCK TABLE devices IN ACCESS EXCLUSIVE MODE"))
    bind.execute(sa.text("LOCK TABLE data_key_bindings IN ACCESS EXCLUSIVE MODE"))
    bind.execute(
        sa.text(
            "LOCK TABLE device_tasks, device_task_payloads, "
            "device_task_pull_requests IN ACCESS EXCLUSIVE MODE"
        )
    )
    bind.execute(
        sa.text("LOCK TABLE api_token_permissions, role_permissions, permissions IN SHARE MODE")
    )
    used = bind.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM device_tasks)\n        OR EXISTS (SELECT 1"
            " FROM device_task_payloads)\n        OR EXISTS (SELECT 1 FROM "
            "device_task_pull_requests)\n        OR EXISTS (SELECT 1 FROM "
            "data_key_bindings WHERE purpose='task_encryption')\n        OR EXISTS "
            "(SELECT 1 FROM api_token_permissions t JOIN permissions p ON "
            "p.id=t.permission_id\n            WHERE p.code IN ('task.read','task.ma"
            "nage','task.reconcile','task.payload.read','task.pull','task.execute')"
            ")\n        OR EXISTS (SELECT 1 FROM role_permissions rp JOIN roles r ON"
            " r.id=rp.role_id\n            JOIN permissions p ON "
            "p.id=rp.permission_id\n            WHERE p.code IN ('task.read','task.m"
            "anage','task.reconcile','task.payload.read','task.pull','task.execute'"
            ")\n            AND NOT (r.code='super_admin' OR (r.code='api_user'"
            "\n                AND p.code IN "
            "('task.read','task.payload.read','task.pull','task.execute'))))"
        )
    )
    if used:
        raise RuntimeError("Device task downgrade requires an unused feature")
    op.execute(
        sa.text(
            "DELETE FROM role_permissions WHERE permission_id IN (SELECT id FROM "
            "permissions WHERE code IN ('task.read','task.manage','task.reconcile',"
            "'task.payload.read','task.pull','task.execute'))"
        )
    )
    op.execute(
        sa.text(
            "DELETE FROM permissions WHERE code IN ('task.read','task.manage','task"
            ".reconcile','task.payload.read','task.pull','task.execute')"
        )
    )
    metadata.drop_all(bind, tables=list(TASK_TABLES))
    op.drop_constraint(op.f("ck_data_key_bindings_purpose"), "data_key_bindings", type_="check")
    op.create_check_constraint(
        op.f("ck_data_key_bindings_purpose"),
        "data_key_bindings",
        "purpose IN ('encryption','dedup')",
    )
