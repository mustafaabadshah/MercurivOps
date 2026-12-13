"""Add bounded observable run events and explicit cancellation intent."""
import sqlalchemy as sa
from alembic import op

revision = "p2_001"
down_revision = "r12_001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("agent_runs", sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table("graph_run_events",
        sa.Column("run_id", sa.String(), sa.ForeignKey("agent_runs.id"), primary_key=True),
        sa.Column("sequence", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("timestamp_ms", sa.BigInteger(), nullable=False),
        sa.Column("payload_json", sa.String(), nullable=False))


def downgrade():
    raise RuntimeError("Restore a verified backup to a new database.")
