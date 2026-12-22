"""WP-10 product recovery: durable conversation workflow links, workflow state revision, onboarding operations."""
import sqlalchemy as sa
from alembic import op

revision = "wp10_001"
down_revision = "m41_001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "engineering_workflow_runs",
        sa.Column("state_revision", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_table(
        "conversation_workflow_links",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("workspace_id", sa.String(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("conversation_id", sa.String(), sa.ForeignKey("conversations.id"), nullable=False),
        sa.Column("user_message_id", sa.Integer(), sa.ForeignKey("chat_messages.id"), nullable=True),
        sa.Column("assistant_message_id", sa.Integer(), sa.ForeignKey("chat_messages.id"), nullable=True),
        sa.Column("agent_run_id", sa.String(), sa.ForeignKey("agent_runs.id"), nullable=True),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("workflow_id", sa.String(), sa.ForeignKey("engineering_workflow_runs.id"), nullable=False),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
    )
    op.create_index(
        "uq_conv_wf_link_with_msg",
        "conversation_workflow_links",
        ["workspace_id", "conversation_id", "user_message_id", "workflow_id"],
        unique=True,
        sqlite_where=sa.text("user_message_id IS NOT NULL"),
        postgresql_where=sa.text("user_message_id IS NOT NULL"),
    )
    op.create_index(
        "uq_conv_wf_link_no_msg",
        "conversation_workflow_links",
        ["workspace_id", "conversation_id", "workflow_id"],
        unique=True,
        sqlite_where=sa.text("user_message_id IS NULL"),
        postgresql_where=sa.text("user_message_id IS NULL"),
    )
    op.create_index(
        "ix_conv_wf_links_conv_created",
        "conversation_workflow_links",
        ["workspace_id", "conversation_id", "created_at"],
    )
    op.create_table(
        "project_onboarding_operations",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("workspace_id", sa.String(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("operation_key", sa.String(), nullable=False),
        sa.Column("request_hash", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=True),
        sa.Column("source_id", sa.String(), nullable=True),
        sa.Column("connection_id", sa.String(), nullable=True),
        sa.Column("resource_id", sa.String(), nullable=True),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
        sa.UniqueConstraint("workspace_id", "created_by", "operation_key", name="uq_proj_onboard_op_key"),
    )


def downgrade():
    op.drop_table("project_onboarding_operations")
    op.drop_index("ix_conv_wf_links_conv_created", table_name="conversation_workflow_links")
    op.drop_index("uq_conv_wf_link_no_msg", table_name="conversation_workflow_links")
    op.drop_index("uq_conv_wf_link_with_msg", table_name="conversation_workflow_links")
    op.drop_table("conversation_workflow_links")
    op.drop_column("engineering_workflow_runs", "state_revision")
