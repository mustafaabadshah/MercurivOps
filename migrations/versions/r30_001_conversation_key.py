"""Which other app's key started a conversation."""
import sqlalchemy as sa
from alembic import op

revision = "r30_001"
down_revision = "r29_001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("conversations", sa.Column("api_token_id", sa.String(), nullable=True))


def downgrade():
    op.drop_column("conversations", "api_token_id")
