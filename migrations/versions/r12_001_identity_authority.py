"""Add identity/lifecycle authority without reassigning historical ownership."""

import sqlalchemy as sa
from alembic import op

revision = "r12_001"
down_revision = "r11_005"
branch_labels = None
depends_on = None


def upgrade():
    for table, name, kind, default in (
        ("users", "status", sa.String(), "ACTIVE"),
        ("users", "auth_version", sa.Integer(), "0"),
        ("sessions", "auth_method", sa.String(), "legacy"),
        ("sessions", "created_at", sa.Integer(), "0"),
        ("sessions", "auth_version", sa.Integer(), "0"),
        ("organizations", "kind", sa.String(), "LEGACY"),
        ("organization_members", "status", sa.String(), "ACTIVE"),
        ("members", "status", sa.String(), "ACTIVE"),
    ):
        op.add_column(table, sa.Column(name, kind, nullable=False, server_default=default))
    op.add_column("api_tokens", sa.Column("expires_at", sa.Integer(), nullable=True))
    with op.batch_alter_table("agent_working_memory") as batch:
        batch.add_column(sa.Column("user_id", sa.String(), nullable=True))
        batch.create_foreign_key("fk_working_memory_user", "users", ["user_id"], ["id"])
        batch.create_unique_constraint(
            "uq_working_memory_owner", ["workspace_id", "project_id", "thread_id", "user_id"]
        )
    op.execute(
        sa.text(
            "UPDATE sessions SET auth_method='local' WHERE user_id IN (SELECT id FROM users WHERE identity LIKE 'email:%')"
        )
    )
    op.execute(
        sa.text(
            "UPDATE sessions SET auth_method='github' WHERE user_id IN (SELECT id FROM users WHERE identity LIKE 'github:%')"
        )
    )
    op.create_table(
        "external_identities",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("issuer", sa.String(), nullable=False),
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.UniqueConstraint("issuer", "subject"),
    )
    op.create_table(
        "identity_login_attempts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("browser_hash", sa.String(), nullable=False),
        sa.Column("nonce_hash", sa.String(), nullable=False),
        sa.Column("verifier_ciphertext", sa.String(), nullable=False),
        sa.Column("config_digest", sa.String(), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.Column("purpose", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id")),
        sa.Column("session_id", sa.String()),
    )
    op.create_table(
        "identity_audit",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("target", sa.String(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
    )


def downgrade():
    raise RuntimeError("Restore a verified backup to a new database.")
