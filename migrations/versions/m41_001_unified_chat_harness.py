"""M41 unified chat harness: durable working-memory repository scope and message provenance."""
import sqlalchemy as sa
from alembic import op

revision = "m41_001"
down_revision = "p7_002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("agent_working_memory", sa.Column("repository_id", sa.String(), nullable=True))
    op.add_column("chat_messages", sa.Column("commit_sha", sa.String(), nullable=True))
    op.add_column("chat_messages", sa.Column("provenance_json", sa.String(), nullable=True))


def downgrade():
    op.drop_column("chat_messages", "provenance_json")
    op.drop_column("chat_messages", "commit_sha")
    op.drop_column("agent_working_memory", "repository_id")
