"""ADR-047 R2: records of editable routes can be replaced in place.

Frozen snapshot; no application mapping imports. Adds the optimistic-lock ``version`` and
``updated_at`` to every record; existing records start at version 1, updated when created.
"""

import sqlalchemy as sa
from alembic import op

revision = "0011_editable_records"
down_revision = "0010_data_routes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    op.add_column(
        "data_records",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column("data_records", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(sa.text("UPDATE data_records SET updated_at = created_at"))
    op.alter_column(
        "data_records", "updated_at", nullable=False, server_default=sa.func.now()
    )
    op.create_check_constraint(op.f("ck_data_records_version"), "data_records", "version >= 1")


def downgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    op.drop_constraint(op.f("ck_data_records_version"), "data_records", type_="check")
    op.drop_column("data_records", "updated_at")
    op.drop_column("data_records", "version")
