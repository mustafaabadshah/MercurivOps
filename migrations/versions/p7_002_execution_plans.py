"""P7.2/M40-A immutable, versioned engineering execution plans."""
import sqlalchemy as sa
from alembic import op

revision = "p7_002"
down_revision = "p7_001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "engineering_execution_plans",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("workspace_id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("workflow_id", sa.String(), nullable=False),
        sa.Column("repository_record_id", sa.String(), nullable=False),
        sa.Column("github_repository_id", sa.BigInteger(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("parent_revision_id", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("base_commit", sa.String(), nullable=True),
        sa.Column("evidence_digest", sa.String(), nullable=False),
        sa.Column("diagnosis_digest", sa.String(), nullable=False),
        sa.Column("patch_digest", sa.String(), nullable=True),
        sa.Column("validation_contract_revision", sa.String(), nullable=False),
        sa.Column("content_digest", sa.String(), nullable=False),
        sa.Column("payload_json", sa.String(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("created_by_role", sa.String(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.ForeignKeyConstraint(["workflow_id"], ["engineering_workflow_runs.id"]),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "workflow_id", "revision"),
        sa.UniqueConstraint("workflow_id", "content_digest"),
    )


def downgrade():
    op.drop_table("engineering_execution_plans")
