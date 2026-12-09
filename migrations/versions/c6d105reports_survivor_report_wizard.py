"""Add per-case lawyer-sharing choice and retry identity for evidence uploads."""
from alembic import op
import sqlalchemy as sa
revision = "c6d105reports"
down_revision = "b6d105workflow"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("case") as batch:
        batch.add_column(sa.Column("lawyer_sharing_allowed", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("case_evidence") as batch:
        batch.add_column(sa.Column("upload_request_hash", sa.String(64), nullable=True))


def downgrade():
    with op.batch_alter_table("case_evidence") as batch:
        batch.drop_column("upload_request_hash")
    with op.batch_alter_table("case") as batch:
        batch.drop_column("lawyer_sharing_allowed")
