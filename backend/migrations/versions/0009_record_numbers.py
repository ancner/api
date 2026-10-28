"""ADR-046 A: per-model auto-increment record numbers.

Frozen snapshot; no application mapping imports. Existing records are numbered once per
model in creation order (created_at, id) starting at 1; the model counter continues after
the highest assigned number, so new submissions never reuse a number.
"""

import sqlalchemy as sa
from alembic import op

revision = "0009_record_numbers"
down_revision = "0008_record_status_and_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    op.add_column(
        "data_types",
        sa.Column("seq_start", sa.BigInteger(), nullable=False, server_default="1"),
    )
    op.add_column(
        "data_types",
        sa.Column("next_seq", sa.BigInteger(), nullable=False, server_default="1"),
    )
    op.add_column("data_records", sa.Column("seq", sa.BigInteger(), nullable=True))
    op.execute(
        sa.text("""UPDATE data_records r SET seq = n.rn
        FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY type_id ORDER BY created_at, id) AS rn
              FROM data_records) n
        WHERE n.id = r.id""")
    )
    op.execute(
        sa.text("""UPDATE data_types t SET next_seq =
        COALESCE((SELECT MAX(seq) FROM data_records r WHERE r.type_id = t.id), 0) + 1""")
    )
    op.alter_column("data_records", "seq", nullable=False)
    op.create_unique_constraint(
        op.f("uq_data_records_type_seq"), "data_records", ["type_id", "seq"]
    )
    op.create_check_constraint(op.f("ck_data_records_seq"), "data_records", "seq >= 1")
    op.create_check_constraint(
        op.f("ck_data_types_seq"), "data_types", "seq_start >= 1 AND next_seq >= seq_start"
    )


def downgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    op.drop_constraint(op.f("ck_data_types_seq"), "data_types", type_="check")
    op.drop_constraint(op.f("ck_data_records_seq"), "data_records", type_="check")
    op.drop_constraint(op.f("uq_data_records_type_seq"), "data_records", type_="unique")
    op.drop_column("data_records", "seq")
    op.drop_column("data_types", "next_seq")
    op.drop_column("data_types", "seq_start")
