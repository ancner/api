"""ADR-047: who may call each method is chosen per data model.

Frozen snapshot; no application mapping imports. ``method_access`` maps a method name to
``members`` / ``key`` / ``public`` for one model; NULL keeps today's behaviour (the older
per-model submit/claim choice, else the route default).
"""

import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0013_method_access"
down_revision = "0012_route_states_lease"
branch_labels = None
depends_on = None


# Which kind of caller each method belongs to (frozen copy of the catalogue's groups).
GROUPS = {
    "create": "submit",
    "batchCreate": "submit",
    "claim": "claim",
    "release": "claim",
    "updateState": "claim",
    "get": "read",
    "list": "read",
    "count": "read",
    "schema": "read",
    "stateStats": "read",
    "exists": "read",
    "search": "read",
    "export": "read",
    "update": "edit",
    "upsert": "edit",
    "increment": "edit",
}
DEFAULT_ACCESS = {"submit": "members", "claim": "members", "read": "members", "edit": "members"}


def upgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    op.add_column("data_type_settings", sa.Column("method_access", JSONB(), nullable=True))
    op.create_check_constraint(
        op.f("ck_data_type_settings_method_access"),
        "data_type_settings",
        "method_access IS NULL OR jsonb_typeof(method_access) = 'object'",
    )
    # Route-level access is no longer a setting: whatever a route allowed becomes each of its
    # models' own per-method choice (unless the model already chose for that whole group), and
    # the route goes back to the members-only default, so nothing opens or closes by surprise.
    bind = op.get_bind()
    routes = bind.execute(sa.text("SELECT id, methods, access FROM data_routes")).all()
    for route_id, methods, access in routes:
        chosen = {
            name: access.get(GROUPS[name], "members")
            for name in methods
            if name in GROUPS and access.get(GROUPS[name], "members") != "members"
        }
        if not chosen:
            continue
        models = bind.execute(
            sa.text("SELECT id FROM data_types WHERE route_id = :r"), {"r": route_id}
        ).all()
        for (type_id,) in models:
            row = bind.execute(
                sa.text(
                    "SELECT submit_access, claim_access, method_access "
                    "FROM data_type_settings WHERE type_id = :t"
                ),
                {"t": type_id},
            ).one_or_none()
            current = dict(row.method_access or {}) if row else {}
            for name, mode in chosen.items():
                group = GROUPS[name]
                if row and (
                    (group == "submit" and row.submit_access)
                    or (group == "claim" and row.claim_access)
                ):
                    continue  # the model's own whole-group choice wins, as before
                current.setdefault(name, mode)
            bind.execute(
                sa.text(
                    "INSERT INTO data_type_settings (type_id, method_access, updated_at) "
                    "VALUES (:t, CAST(:m AS jsonb), now()) "
                    "ON CONFLICT (type_id) DO UPDATE SET method_access = CAST(:m AS jsonb)"
                ),
                {"t": type_id, "m": json.dumps(current)},
            )
        bind.execute(
            sa.text("UPDATE data_routes SET access = CAST(:a AS jsonb) WHERE id = :r"),
            {"a": json.dumps(DEFAULT_ACCESS), "r": route_id},
        )


def downgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    op.drop_constraint(
        op.f("ck_data_type_settings_method_access"), "data_type_settings", type_="check"
    )
    op.drop_column("data_type_settings", "method_access")
