"""Durable ownership and run association. Historical runs retain unknown ownership."""
import sqlalchemy as sa
from alembic import op

revision = "r11_002"
down_revision = "r11_001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("agent_runs", sa.Column("user_id", sa.String(), nullable=True))
    op.add_column("agent_runs", sa.Column("conversation_id", sa.String(), nullable=True))
    op.add_column("agent_runs", sa.Column("thread_id", sa.String(), nullable=True))
    op.add_column("agent_runs", sa.Column("result_json", sa.String(), nullable=True))
    # Batch mode preserves populated SQLite development tables and creates real FKs.
    with op.batch_alter_table("agent_runs") as batch:
        batch.create_foreign_key("fk_agent_runs_user", "users", ["user_id"], ["id"])
        batch.create_foreign_key("fk_agent_runs_conversation", "conversations", ["conversation_id"], ["id"])
    op.create_index("ix_agent_runs_thread_id", "agent_runs", ["thread_id"])
    op.create_table(
        "graph_threads",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("workspace_id", sa.String(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("conversation_id", sa.String(), sa.ForeignKey("conversations.id")),
        sa.Column("active_run_id", sa.String(), sa.ForeignKey("agent_runs.id")),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
    )
    op.create_table(
        "graph_plan_consumptions",
        sa.Column("workspace_id", sa.String(), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("plan_digest", sa.String(), primary_key=True),
        sa.Column("thread_id", sa.String(), sa.ForeignKey("graph_threads.id"), nullable=False),
    )


def downgrade():
    raise RuntimeError("Restore a verified backup to a new database.")
