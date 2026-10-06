"""Initial identity schema and fixed permission catalog (ADR-016).

Downgrade destroys identity/audit data. Only disposable empty test databases
may run it without separate destructive-operation authorization.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_identity"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Frozen schema snapshot: never import current application metadata here.
    op.create_table(
        "identity_guard",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("bootstrapped_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("id = 1", name=op.f("ck_identity_guard_singleton")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_identity_guard")),
    )
    op.create_table(
        "permissions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("machine_allowed", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_permissions")),
        sa.UniqueConstraint("code", name=op.f("uq_permissions_code")),
    )
    op.create_table(
        "roles",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("principal_type", sa.String(length=8), nullable=False),
        sa.CheckConstraint(
            "principal_type IN ('human','machine')", name=op.f("ck_roles_principal_type")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_roles")),
        sa.UniqueConstraint("code", name=op.f("uq_roles_code")),
        sa.UniqueConstraint("id", "principal_type", name=op.f("uq_roles_id")),
    )
    op.create_table(
        "security_audit_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("actor_id", sa.UUID(), nullable=True),
        sa.Column("actor_type", sa.String(length=16), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_id", sa.UUID(), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_audit_events")),
    )
    op.create_index(
        "ix_security_audit_events_occurred_id",
        "security_audit_events",
        ["occurred_at", "id"],
        unique=False,
    )
    op.create_table(
        "role_permissions",
        sa.Column("role_id", sa.UUID(), nullable=False),
        sa.Column("permission_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["permission_id"],
            ["permissions.id"],
            name=op.f("fk_role_permissions_permission_id_permissions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["role_id"],
            ["roles.id"],
            name=op.f("fk_role_permissions_role_id_roles"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("role_id", "permission_id", name=op.f("pk_role_permissions")),
    )
    op.create_index(
        "ix_role_permissions_permission_id", "role_permissions", ["permission_id"], unique=False
    )
    op.create_table(
        "users",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=100), nullable=False),
        sa.Column("principal_type", sa.String(length=8), nullable=False),
        sa.Column("role_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("must_change_password", sa.Boolean(), nullable=False),
        sa.Column("password_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("auth_epoch", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(principal_type = 'human' AND password_hash IS NOT NULL "
            "AND length(password_hash) > 0) OR (principal_type = 'machine' "
            "AND password_hash IS NULL AND password_expires_at IS NULL "
            "AND NOT must_change_password)",
            name=op.f("ck_users_password_identity"),
        ),
        sa.CheckConstraint("status IN ('active','disabled')", name=op.f("ck_users_status")),
        sa.CheckConstraint(
            "username ~ '^[a-z0-9][a-z0-9_.-]{2,63}$'", name=op.f("ck_users_username")
        ),
        sa.CheckConstraint(
            "(password_expires_at IS NULL AND NOT must_change_password) OR "
            "(password_expires_at IS NOT NULL AND must_change_password)",
            name=op.f("ck_users_temporary_password"),
        ),
        sa.CheckConstraint("auth_epoch >= 1", name=op.f("ck_users_auth_epoch")),
        sa.CheckConstraint(
            "length(display_name) BETWEEN 1 AND 100", name=op.f("ck_users_display_name")
        ),
        sa.ForeignKeyConstraint(
            ["role_id", "principal_type"],
            ["roles.id", "roles.principal_type"],
            name=op.f("fk_users_role_id_roles"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("username", name=op.f("uq_users_username")),
    )
    op.create_index("ix_users_created_id", "users", ["created_at", "id"], unique=False)
    op.create_index("ix_users_role_status_id", "users", ["role_id", "status", "id"], unique=False)
    op.create_table(
        "api_tokens",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("secret_digest", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "created_at < expires_at AND expires_at <= created_at + interval '90 days'",
            name=op.f("ck_api_tokens_time_order"),
        ),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 100", name=op.f("ck_api_tokens_name")),
        sa.CheckConstraint("octet_length(secret_digest) = 32", name=op.f("ck_api_tokens_digest")),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_api_tokens_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_api_tokens_user_id_users"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_tokens")),
        sa.UniqueConstraint("secret_digest", name=op.f("uq_api_tokens_secret_digest")),
    )
    op.create_index("ix_api_tokens_expires_at", "api_tokens", ["expires_at"], unique=False)
    op.create_index(
        "ix_api_tokens_user_created_id", "api_tokens", ["user_id", "created_at", "id"], unique=False
    )
    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("auth_epoch", sa.BigInteger(), nullable=False),
        sa.Column("csrf_nonce", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_refreshed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("idle_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("absolute_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reauthenticated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revocation_reason", sa.String(length=32), nullable=True),
        sa.CheckConstraint(
            "(revoked_at IS NULL) = (revocation_reason IS NULL)",
            name=op.f("ck_auth_sessions_revocation_pair"),
        ),
        sa.CheckConstraint("auth_epoch >= 1", name=op.f("ck_auth_sessions_auth_epoch")),
        sa.CheckConstraint(
            "created_at <= last_refreshed_at AND last_refreshed_at <= idle_expires_at "
            "AND idle_expires_at <= absolute_expires_at",
            name=op.f("ck_auth_sessions_time_order"),
        ),
        sa.CheckConstraint(
            "octet_length(csrf_nonce) = 32", name=op.f("ck_auth_sessions_csrf_nonce")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_auth_sessions_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_sessions")),
    )
    op.create_index(
        "ix_auth_sessions_absolute_expires_at",
        "auth_sessions",
        ["absolute_expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_auth_sessions_user_created_id",
        "auth_sessions",
        ["user_id", "created_at", "id"],
        unique=False,
    )
    op.create_table(
        "api_token_permissions",
        sa.Column("token_id", sa.UUID(), nullable=False),
        sa.Column("permission_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["permission_id"],
            ["permissions.id"],
            name=op.f("fk_api_token_permissions_permission_id_permissions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["token_id"],
            ["api_tokens.id"],
            name=op.f("fk_api_token_permissions_token_id_api_tokens"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("token_id", "permission_id", name=op.f("pk_api_token_permissions")),
    )
    op.create_index(
        "ix_api_token_permissions_permission_id",
        "api_token_permissions",
        ["permission_id"],
        unique=False,
    )
    op.create_table(
        "refresh_credentials",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("session_id", sa.UUID(), nullable=False),
        sa.Column("secret_digest", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "created_at < expires_at AND (consumed_at IS NULL OR consumed_at >= created_at)",
            name=op.f("ck_refresh_credentials_time_order"),
        ),
        sa.CheckConstraint(
            "octet_length(secret_digest) = 32", name=op.f("ck_refresh_credentials_digest")
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["auth_sessions.id"],
            name=op.f("fk_refresh_credentials_session_id_auth_sessions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_refresh_credentials")),
        sa.UniqueConstraint("secret_digest", name=op.f("uq_refresh_credentials_secret_digest")),
    )
    op.create_index(
        "ix_refresh_credentials_session_id", "refresh_credentials", ["session_id"], unique=False
    )
    op.create_index(
        "uq_refresh_credentials_current",
        "refresh_credentials",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("consumed_at IS NULL"),
    )
    # ### end Alembic commands ###
    # Fixed non-secret seeds. No account, hash, session, or Token is created.
    op.bulk_insert(
        sa.table(
            "roles",
            sa.column("id", sa.UUID()),
            sa.column("code", sa.String()),
            sa.column("principal_type", sa.String()),
        ),
        [
            {
                "id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "code": "super_admin",
                "principal_type": "human",
            },
            {
                "id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "code": "admin",
                "principal_type": "human",
            },
            {
                "id": "35d9b446-2e77-47f3-90f2-ce88d49beeab",
                "code": "user",
                "principal_type": "human",
            },
            {
                "id": "193e1344-341e-40da-9d2c-38c3572afbec",
                "code": "api_user",
                "principal_type": "machine",
            },
        ],
    )
    op.bulk_insert(
        sa.table(
            "permissions",
            sa.column("id", sa.UUID()),
            sa.column("code", sa.String()),
            sa.column("machine_allowed", sa.Boolean()),
        ),
        [
            {
                "id": "2ecd16c7-0d26-4e87-91ba-b610f0180ae2",
                "code": "profile.read",
                "machine_allowed": True,
            },
            {
                "id": "fcb43719-0118-433d-b173-d4855b6c8e46",
                "code": "profile.password.change",
                "machine_allowed": False,
            },
            {
                "id": "bf764c0d-71b8-4700-a2d6-0533302cc988",
                "code": "session.read",
                "machine_allowed": False,
            },
            {
                "id": "d20c75ad-d8f9-49a6-b6e4-992ec8cb70ad",
                "code": "session.revoke",
                "machine_allowed": False,
            },
            {
                "id": "819669b7-2a41-4c2e-823e-b570ea997457",
                "code": "user.read",
                "machine_allowed": False,
            },
            {
                "id": "914f9833-bb48-4178-918b-b1a5558eae42",
                "code": "user.create",
                "machine_allowed": False,
            },
            {
                "id": "d34cf40a-9ab3-4b45-8ac8-f71e2c406abf",
                "code": "user.status.update",
                "machine_allowed": False,
            },
            {
                "id": "33d43d68-e2f5-48d5-ae76-353d85b4f7be",
                "code": "user.role.update",
                "machine_allowed": False,
            },
            {
                "id": "bab1c589-17a5-4410-8f3b-b620f41a0bb8",
                "code": "user.password.reset",
                "machine_allowed": False,
            },
            {
                "id": "8098fa38-fd2c-4035-a272-24041da85f95",
                "code": "token.read",
                "machine_allowed": False,
            },
            {
                "id": "a9ebb36b-598f-4c1e-b20d-485fb125f1c3",
                "code": "token.issue",
                "machine_allowed": False,
            },
            {
                "id": "036ae3c2-5d74-4ebe-bc78-4aa0bb04ed9c",
                "code": "token.revoke",
                "machine_allowed": False,
            },
            {
                "id": "728e5175-5688-4612-b32f-d57b69700bf7",
                "code": "audit.read",
                "machine_allowed": False,
            },
        ],
    )
    op.bulk_insert(
        sa.table(
            "role_permissions",
            sa.column("role_id", sa.UUID()),
            sa.column("permission_id", sa.UUID()),
        ),
        [
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "2ecd16c7-0d26-4e87-91ba-b610f0180ae2",
            },
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "fcb43719-0118-433d-b173-d4855b6c8e46",
            },
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "bf764c0d-71b8-4700-a2d6-0533302cc988",
            },
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "d20c75ad-d8f9-49a6-b6e4-992ec8cb70ad",
            },
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "819669b7-2a41-4c2e-823e-b570ea997457",
            },
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "914f9833-bb48-4178-918b-b1a5558eae42",
            },
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "d34cf40a-9ab3-4b45-8ac8-f71e2c406abf",
            },
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "33d43d68-e2f5-48d5-ae76-353d85b4f7be",
            },
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "bab1c589-17a5-4410-8f3b-b620f41a0bb8",
            },
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "8098fa38-fd2c-4035-a272-24041da85f95",
            },
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "a9ebb36b-598f-4c1e-b20d-485fb125f1c3",
            },
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "036ae3c2-5d74-4ebe-bc78-4aa0bb04ed9c",
            },
            {
                "role_id": "f11f0ef7-df86-4c63-bad1-716b1739c543",
                "permission_id": "728e5175-5688-4612-b32f-d57b69700bf7",
            },
            {
                "role_id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "permission_id": "2ecd16c7-0d26-4e87-91ba-b610f0180ae2",
            },
            {
                "role_id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "permission_id": "fcb43719-0118-433d-b173-d4855b6c8e46",
            },
            {
                "role_id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "permission_id": "bf764c0d-71b8-4700-a2d6-0533302cc988",
            },
            {
                "role_id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "permission_id": "d20c75ad-d8f9-49a6-b6e4-992ec8cb70ad",
            },
            {
                "role_id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "permission_id": "819669b7-2a41-4c2e-823e-b570ea997457",
            },
            {
                "role_id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "permission_id": "914f9833-bb48-4178-918b-b1a5558eae42",
            },
            {
                "role_id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "permission_id": "d34cf40a-9ab3-4b45-8ac8-f71e2c406abf",
            },
            {
                "role_id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "permission_id": "33d43d68-e2f5-48d5-ae76-353d85b4f7be",
            },
            {
                "role_id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "permission_id": "bab1c589-17a5-4410-8f3b-b620f41a0bb8",
            },
            {
                "role_id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "permission_id": "8098fa38-fd2c-4035-a272-24041da85f95",
            },
            {
                "role_id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "permission_id": "a9ebb36b-598f-4c1e-b20d-485fb125f1c3",
            },
            {
                "role_id": "606a7aaf-65e0-4a64-a731-af76327138c7",
                "permission_id": "036ae3c2-5d74-4ebe-bc78-4aa0bb04ed9c",
            },
            {
                "role_id": "35d9b446-2e77-47f3-90f2-ce88d49beeab",
                "permission_id": "2ecd16c7-0d26-4e87-91ba-b610f0180ae2",
            },
            {
                "role_id": "35d9b446-2e77-47f3-90f2-ce88d49beeab",
                "permission_id": "fcb43719-0118-433d-b173-d4855b6c8e46",
            },
            {
                "role_id": "35d9b446-2e77-47f3-90f2-ce88d49beeab",
                "permission_id": "bf764c0d-71b8-4700-a2d6-0533302cc988",
            },
            {
                "role_id": "35d9b446-2e77-47f3-90f2-ce88d49beeab",
                "permission_id": "d20c75ad-d8f9-49a6-b6e4-992ec8cb70ad",
            },
            {
                "role_id": "35d9b446-2e77-47f3-90f2-ce88d49beeab",
                "permission_id": "819669b7-2a41-4c2e-823e-b570ea997457",
            },
            {
                "role_id": "35d9b446-2e77-47f3-90f2-ce88d49beeab",
                "permission_id": "8098fa38-fd2c-4035-a272-24041da85f95",
            },
            {
                "role_id": "35d9b446-2e77-47f3-90f2-ce88d49beeab",
                "permission_id": "a9ebb36b-598f-4c1e-b20d-485fb125f1c3",
            },
            {
                "role_id": "35d9b446-2e77-47f3-90f2-ce88d49beeab",
                "permission_id": "036ae3c2-5d74-4ebe-bc78-4aa0bb04ed9c",
            },
            {
                "role_id": "193e1344-341e-40da-9d2c-38c3572afbec",
                "permission_id": "2ecd16c7-0d26-4e87-91ba-b610f0180ae2",
            },
        ],
    )
    op.bulk_insert(sa.table("identity_guard", sa.column("id", sa.SmallInteger())), [{"id": 1}])


def downgrade() -> None:
    op.drop_table("refresh_credentials")
    op.drop_table("api_token_permissions")
    op.drop_table("auth_sessions")
    op.drop_table("api_tokens")
    op.drop_table("users")
    op.drop_table("role_permissions")
    op.drop_table("security_audit_events")
    op.drop_table("roles")
    op.drop_table("permissions")
    op.drop_table("identity_guard")
