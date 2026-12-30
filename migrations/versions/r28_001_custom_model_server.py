"""The workspace's own model server."""
import sqlalchemy as sa
from alembic import op

revision = "r28_001"
down_revision = "r27_001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workspace_custom_servers",
        sa.Column("workspace_id", sa.String(), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("base_url", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("tools", sa.Boolean(), nullable=False),
        sa.Column("checked_at", sa.Integer(), nullable=False),
    )


def downgrade():
    op.drop_table("workspace_custom_servers")
