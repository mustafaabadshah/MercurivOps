"""Tenant-owned durable agent stage and evidence state for resumable execution."""
import sqlalchemy as sa
from alembic import op

revision = "r26_001"
down_revision = "wp10_001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "agent_stage_state",
        sa.Column("thread_id", sa.String(), sa.ForeignKey("graph_threads.id"), primary_key=True),
        sa.Column("workspace_id", sa.String(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("payload_json", sa.String(), nullable=False),
    )


def downgrade():
    op.drop_table("agent_stage_state")
