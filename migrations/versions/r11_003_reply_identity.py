"""Idempotent reconciliation between graph completion and conversation replies."""
import sqlalchemy as sa
from alembic import op

revision = "r11_003"
down_revision = "r11_002"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("chat_messages") as batch:
        batch.add_column(sa.Column("run_id", sa.String(), nullable=True))
        batch.create_foreign_key("fk_chat_message_run", "agent_runs", ["run_id"], ["id"])
        batch.create_unique_constraint("uq_chat_message_run", ["run_id"])
    op.create_index("ix_run_conversation", "agent_runs", ["conversation_id"])


def downgrade():
    raise RuntimeError("Restore a verified backup to a new database.")
