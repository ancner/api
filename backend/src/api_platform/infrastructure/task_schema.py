"""ADR-027 task facts. Creation belongs only to explicit Alembic migration 0006."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from api_platform.infrastructure.data_schema import data_key_bindings as data_key_bindings
from api_platform.infrastructure.identity_schema import metadata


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


device_tasks, device_task_payloads, device_task_pull_requests = build_task_tables(metadata)
