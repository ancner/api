"""ADR-048: open request fields and limit rules per data model.

Frozen snapshot; no application mapping imports. ``open_fields`` is a JSON array of names and
``rate_rules`` a JSON array of rules; NULL keeps today's single per-address allowance.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0014_open_field_limits"
down_revision = "0013_method_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("data_type_settings", sa.Column("open_fields", JSONB, nullable=True))
    op.add_column("data_type_settings", sa.Column("rate_rules", JSONB, nullable=True))
    op.create_check_constraint(
        op.f("ck_data_type_settings_open_fields"),
        "data_type_settings",
        "open_fields IS NULL OR jsonb_typeof(open_fields) = 'array'",
    )
    op.create_check_constraint(
        op.f("ck_data_type_settings_rate_rules"),
        "data_type_settings",
        "rate_rules IS NULL OR jsonb_typeof(rate_rules) = 'array'",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_data_type_settings_rate_rules"), "data_type_settings", type_="check"
    )
    op.drop_constraint(
        op.f("ck_data_type_settings_open_fields"), "data_type_settings", type_="check"
    )
    op.drop_column("data_type_settings", "rate_rules")
    op.drop_column("data_type_settings", "open_fields")
