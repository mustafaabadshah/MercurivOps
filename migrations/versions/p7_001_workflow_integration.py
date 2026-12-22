"""P7.1 persisted engineering workflow runs and hash-chained audit events."""
import sqlalchemy as sa
from alembic import op

revision = "p7_001"
down_revision = "p3_001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "engineering_workflow_runs",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("workspace_id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("repository_record_id", sa.String(), nullable=False),
        sa.Column("github_repository_id", sa.BigInteger(), nullable=False),
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("repository_full_name", sa.String(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("created_by_role", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("objective", sa.String(), nullable=False),
        sa.Column("request_json", sa.String(), nullable=False, server_default="{}"),
        sa.Column("result_json", sa.String(), nullable=True),
        sa.Column("failure_json", sa.String(), nullable=True),
        sa.Column("proposal_id", sa.String(), nullable=True),
        sa.Column("proposal_digest", sa.String(), nullable=True),
        sa.Column("approval_digest", sa.String(), nullable=True),
        sa.Column("approval_json", sa.String(), nullable=True),
        sa.Column("idempotency_key", sa.String(), nullable=True),
        sa.Column("request_hash", sa.String(), nullable=False, server_default=""),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("lease_token", sa.String(), nullable=True),
        sa.Column("lease_owner", sa.String(), nullable=True),
        sa.Column("lease_expires_at", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
        sa.Column("resumed_at", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "created_by", "idempotency_key"),
    )
    op.create_table(
        "engineering_workflow_audit_events",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("workspace_id", sa.String(), nullable=False),
        sa.Column("workflow_id", sa.String(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("recorded_at", sa.String(), nullable=False),
        sa.Column("detail_json", sa.String(), nullable=False, server_default="{}"),
        sa.Column("prev_digest", sa.String(), nullable=False),
        sa.Column("event_digest", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.ForeignKeyConstraint(["workflow_id"], ["engineering_workflow_runs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workflow_id", "sequence"),
    )


def downgrade():
    op.drop_table("engineering_workflow_audit_events")
    op.drop_table("engineering_workflow_runs")
