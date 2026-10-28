"""Optional recoverable storage of issued API Tokens (encrypted, super-admin reveal only).

Adds three nullable columns; existing tokens keep only their digest and stay unrevealable.
"""

import sqlalchemy as sa
from alembic import op

revision = "0007_token_vault"
down_revision = "0006_device_tasks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    op.add_column("api_tokens", sa.Column("secret_key_id", sa.String(64), nullable=True))
    op.add_column("api_tokens", sa.Column("secret_nonce", sa.LargeBinary(), nullable=True))
    op.add_column("api_tokens", sa.Column("secret_ciphertext", sa.LargeBinary(), nullable=True))
    op.create_check_constraint(
        op.f("ck_api_tokens_vault"),
        "api_tokens",
        "(secret_key_id IS NULL) = (secret_nonce IS NULL) "
        "AND (secret_nonce IS NULL) = (secret_ciphertext IS NULL)",
    )


def downgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '3000ms'"))
    op.drop_constraint(op.f("ck_api_tokens_vault"), "api_tokens", type_="check")
    op.drop_column("api_tokens", "secret_ciphertext")
    op.drop_column("api_tokens", "secret_nonce")
    op.drop_column("api_tokens", "secret_key_id")
