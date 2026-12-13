"""Add run-owned conservative reservations without changing historical usage."""
import sqlalchemy as sa
from alembic import op

revision = "p2_002"
down_revision = "p2_001"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("agent_runs") as batch:
        batch.add_column(sa.Column("allowance_root_id", sa.String(), nullable=True))
        batch.create_foreign_key("fk_agent_run_allowance_root", "agent_runs", ["allowance_root_id"], ["id"])
    with op.batch_alter_table("graph_threads") as batch:
        batch.add_column(sa.Column("allowance_run_id", sa.String(), nullable=True))
        batch.create_foreign_key("fk_graph_allowance_root", "agent_runs", ["allowance_run_id"], ["id"])
    op.create_table("run_allowances",
        sa.Column("root_run_id", sa.String(), sa.ForeignKey("agent_runs.id"), primary_key=True),
        sa.Column("limits_json", sa.String(), nullable=False),
        *[sa.Column(name, sa.Integer(), nullable=False, server_default="0") for name in (
            "consumed_units", "reserved_units", "model_calls", "tool_calls", "delegations")],
        sa.Column("reserved_cost_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("estimated_cost_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("deadline_at", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(), nullable=False, server_default="ACTIVE"))
    op.create_table("model_reservations",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("root_run_id", sa.String(), sa.ForeignKey("run_allowances.root_run_id"), nullable=False),
        sa.Column("attempt_id", sa.String(), sa.ForeignKey("agent_runs.id"), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=True),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("capacity_units", sa.Integer(), nullable=False),
        sa.Column("capacity_cost_micros", sa.BigInteger(), nullable=False),
        sa.Column("actual_input", sa.Integer(), nullable=True),
        sa.Column("actual_output", sa.Integer(), nullable=True),
        sa.Column("identity_json", sa.String(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False))


def downgrade():
    raise RuntimeError("Restore a verified backup to a new database.")
