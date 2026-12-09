"""Store case-specific approval to share a saved legal name."""
import sqlalchemy as sa
from alembic import op

revision = "f6d130privatelegalname"
down_revision = "d6d130survivoralias"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("case", sa.Column("legal_name_approval", sa.String(64)))


def downgrade():
    op.drop_column("case", "legal_name_approval")
