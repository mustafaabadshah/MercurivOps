"""Add account-qualified chat context and project source resource links."""
import sqlalchemy as sa
from alembic import op

revision = "p3_001"
down_revision = "p2_002"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("conversations") as batch:
        batch.add_column(sa.Column("account_resource_id", sa.String(), nullable=True))
    with op.batch_alter_table("project_sources") as batch:
        batch.add_column(sa.Column("connection_id", sa.String(), nullable=True))
        batch.add_column(sa.Column("resource_id", sa.String(), nullable=True))


def downgrade():
    with op.batch_alter_table("project_sources") as batch:
        batch.drop_column("resource_id")
        batch.drop_column("connection_id")
    with op.batch_alter_table("conversations") as batch:
        batch.drop_column("account_resource_id")
