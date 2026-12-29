"""One saved goal per chat."""
import sqlalchemy as sa
from alembic import op

revision = "r27_001"
down_revision = "r26_001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "chat_goals",
        sa.Column("conversation_id", sa.String(), sa.ForeignKey("conversations.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("workspace_id", sa.String(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("trained", sa.String(), nullable=True),
        sa.Column("updated_at", sa.Integer(), nullable=False),
    )


def downgrade():
    op.drop_table("chat_goals")
