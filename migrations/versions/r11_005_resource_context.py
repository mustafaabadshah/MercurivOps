"""Preserve the resource context of governed graph conversations."""
import sqlalchemy as sa
from alembic import op

revision = "r11_005"
down_revision = "r11_004"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("graph_threads") as batch:
        batch.add_column(sa.Column("project_id", sa.String(), nullable=True))
        batch.add_column(sa.Column("repository_id", sa.String(), nullable=True))
        batch.create_foreign_key("fk_graph_project", "projects", ["project_id"], ["id"])
        batch.create_foreign_key("fk_graph_repository", "repositories", ["repository_id"], ["id"])
    op.execute(sa.text(
        "UPDATE graph_threads SET project_id = (SELECT project_id FROM conversations "
        "WHERE conversations.id = graph_threads.conversation_id), "
        "repository_id = (SELECT repository_id FROM conversations "
        "WHERE conversations.id = graph_threads.conversation_id) WHERE conversation_id IS NOT NULL"
    ))


def downgrade():
    raise RuntimeError("Restore a verified backup to a new database.")
