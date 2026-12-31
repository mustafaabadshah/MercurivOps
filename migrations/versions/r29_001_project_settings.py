"""Settings and keys of a project's app, encrypted."""
import sqlalchemy as sa
from alembic import op

revision = "r29_001"
down_revision = "r28_001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "project_settings",
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), primary_key=True),
        sa.Column("name", sa.String(), primary_key=True),
        sa.Column("workspace_id", sa.String(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("ciphertext", sa.String(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
    )


def downgrade():
    op.drop_table("project_settings")
