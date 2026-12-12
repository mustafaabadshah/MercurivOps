"""Require a valid workspace membership for newly governed graph threads."""
from alembic import op

revision = "r11_004"
down_revision = "r11_003"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("graph_threads") as batch:
        batch.create_foreign_key("fk_graph_thread_member", "members",
                                 ["workspace_id", "user_id"], ["workspace_id", "user_id"])


def downgrade():
    raise RuntimeError("Restore a verified backup to a new database.")
