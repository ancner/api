"""ADR-047 R3: per-route state names and claim leases.

Frozen snapshot; no application mapping imports. ``states`` renames the four fixed record
states for one route (NULL = the default names); ``lease_seconds`` makes a claimed record
return to "unused" when it is not reported on in time (NULL = never).
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012_route_states_lease"
down_revision = "0011_editable_records"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    op.add_column("data_routes", sa.Column("states", JSONB(), nullable=True))
    op.add_column("data_routes", sa.Column("lease_seconds", sa.Integer(), nullable=True))
    op.create_check_constraint(
        op.f("ck_data_routes_states"),
        "data_routes",
        "states IS NULL OR jsonb_typeof(states) = 'object'",
    )
    op.create_check_constraint(
        op.f("ck_data_routes_lease_seconds"),
        "data_routes",
        "lease_seconds IS NULL OR lease_seconds BETWEEN 10 AND 604800",
    )


def downgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    op.drop_constraint(op.f("ck_data_routes_lease_seconds"), "data_routes", type_="check")
    op.drop_constraint(op.f("ck_data_routes_states"), "data_routes", type_="check")
    op.drop_column("data_routes", "lease_seconds")
    op.drop_column("data_routes", "states")
