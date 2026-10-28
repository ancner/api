"""SQLAlchemy Core persistence mapping. Migrations own creation, never startup."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

metadata = sa.MetaData(
    naming_convention={
        "pk": "pk_%(table_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
    }
)

roles = sa.Table(
    "roles",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("code", sa.String(32), nullable=False, unique=True),
    sa.Column("principal_type", sa.String(8), nullable=False),
    sa.UniqueConstraint("id", "principal_type"),
    sa.CheckConstraint("principal_type IN ('human','machine')", name="principal_type"),
)
permissions = sa.Table(
    "permissions",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("code", sa.String(64), nullable=False, unique=True),
    sa.Column("machine_allowed", sa.Boolean, nullable=False),
)
role_permissions = sa.Table(
    "role_permissions",
    metadata,
    sa.Column(
        "role_id",
        UUID(as_uuid=True),
        sa.ForeignKey("roles.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column(
        "permission_id",
        UUID(as_uuid=True),
        sa.ForeignKey("permissions.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Index("ix_role_permissions_permission_id", "permission_id"),
)
users = sa.Table(
    "users",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("username", sa.String(64), nullable=False, unique=True),
    sa.Column("display_name", sa.String(100), nullable=False),
    sa.Column("principal_type", sa.String(8), nullable=False),
    sa.Column("role_id", UUID(as_uuid=True), nullable=False),
    sa.Column("status", sa.String(8), nullable=False),
    sa.Column("password_hash", sa.Text, nullable=True),
    sa.Column("must_change_password", sa.Boolean, nullable=False),
    sa.Column("password_expires_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("auth_epoch", sa.BigInteger, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["role_id", "principal_type"], ["roles.id", "roles.principal_type"], ondelete="RESTRICT"
    ),
    sa.CheckConstraint("username ~ '^[a-z0-9][a-z0-9_.-]{2,63}$'", name="username"),
    sa.CheckConstraint("length(display_name) BETWEEN 1 AND 100", name="display_name"),
    sa.CheckConstraint("status IN ('active','disabled')", name="status"),
    sa.CheckConstraint("auth_epoch >= 1", name="auth_epoch"),
    sa.CheckConstraint(
        "(principal_type = 'human' AND password_hash IS NOT NULL AND length(password_hash) > 0) OR "
        "(principal_type = 'machine' AND password_hash IS NULL "
        "AND password_expires_at IS NULL AND NOT must_change_password)",
        name="password_identity",
    ),
    sa.CheckConstraint(
        "(password_expires_at IS NULL AND NOT must_change_password) OR "
        "(password_expires_at IS NOT NULL AND must_change_password)",
        name="temporary_password",
    ),
    sa.Index("ix_users_role_status_id", "role_id", "status", "id"),
    sa.Index("ix_users_created_id", "created_at", "id"),
)
auth_sessions = sa.Table(
    "auth_sessions",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "user_id",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("auth_epoch", sa.BigInteger, nullable=False),
    sa.Column("csrf_nonce", sa.LargeBinary, nullable=False),
    *[
        sa.Column(name, sa.DateTime(timezone=True), nullable=False)
        for name in ("created_at", "last_refreshed_at", "idle_expires_at", "absolute_expires_at")
    ],
    sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("reauthenticated_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("revocation_reason", sa.String(32), nullable=True),
    sa.CheckConstraint("auth_epoch >= 1", name="auth_epoch"),
    sa.CheckConstraint("octet_length(csrf_nonce) = 32", name="csrf_nonce"),
    sa.CheckConstraint(
        "created_at <= last_refreshed_at AND last_refreshed_at <= idle_expires_at "
        "AND idle_expires_at <= absolute_expires_at",
        name="time_order",
    ),
    sa.CheckConstraint(
        "(revoked_at IS NULL) = (revocation_reason IS NULL)", name="revocation_pair"
    ),
    sa.Index("ix_auth_sessions_user_created_id", "user_id", "created_at", "id"),
    sa.Index("ix_auth_sessions_absolute_expires_at", "absolute_expires_at"),
)
refresh_credentials = sa.Table(
    "refresh_credentials",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "session_id",
        UUID(as_uuid=True),
        sa.ForeignKey("auth_sessions.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("secret_digest", sa.LargeBinary, nullable=False, unique=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("octet_length(secret_digest) = 32", name="digest"),
    sa.CheckConstraint(
        "created_at < expires_at AND (consumed_at IS NULL OR consumed_at >= created_at)",
        name="time_order",
    ),
    sa.Index("ix_refresh_credentials_session_id", "session_id"),
    sa.Index(
        "uq_refresh_credentials_current",
        "session_id",
        unique=True,
        postgresql_where=sa.text("consumed_at IS NULL"),
    ),
)
api_tokens = sa.Table(
    "api_tokens",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "user_id",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("name", sa.String(100), nullable=False),
    sa.Column("secret_digest", sa.LargeBinary, nullable=False, unique=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "created_by",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("secret_key_id", sa.String(64), nullable=True),
    sa.Column("secret_nonce", sa.LargeBinary, nullable=True),
    sa.Column("secret_ciphertext", sa.LargeBinary, nullable=True),
    sa.CheckConstraint(
        "(secret_key_id IS NULL) = (secret_nonce IS NULL) "
        "AND (secret_nonce IS NULL) = (secret_ciphertext IS NULL)",
        name="vault",
    ),
    sa.CheckConstraint("octet_length(secret_digest) = 32", name="digest"),
    sa.CheckConstraint("length(name) BETWEEN 1 AND 100", name="name"),
    sa.CheckConstraint(
        "created_at < expires_at AND expires_at <= created_at + interval '90 days'",
        name="time_order",
    ),
    sa.Index("ix_api_tokens_user_created_id", "user_id", "created_at", "id"),
    sa.Index("ix_api_tokens_expires_at", "expires_at"),
)
api_token_permissions = sa.Table(
    "api_token_permissions",
    metadata,
    sa.Column(
        "token_id",
        UUID(as_uuid=True),
        sa.ForeignKey("api_tokens.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Column(
        "permission_id",
        UUID(as_uuid=True),
        sa.ForeignKey("permissions.id", ondelete="RESTRICT"),
        primary_key=True,
    ),
    sa.Index("ix_api_token_permissions_permission_id", "permission_id"),
)
security_audit_events = sa.Table(
    "security_audit_events",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("actor_id", UUID(as_uuid=True), nullable=True),
    sa.Column("actor_type", sa.String(16), nullable=False),
    sa.Column("action", sa.String(64), nullable=False),
    sa.Column("target_id", UUID(as_uuid=True), nullable=True),
    sa.Column("outcome", sa.String(16), nullable=False),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("request_id", sa.String(64), nullable=True),
    sa.Column("details", JSONB, nullable=False),
    sa.Index("ix_security_audit_events_occurred_id", "occurred_at", "id"),
)
identity_guard = sa.Table(
    "identity_guard",
    metadata,
    sa.Column("id", sa.SmallInteger, primary_key=True, autoincrement=False),
    sa.Column("bootstrapped_at", sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("id = 1", name="singleton"),
)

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
