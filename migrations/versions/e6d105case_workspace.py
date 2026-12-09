"""Add reviewed intake fields without inventing historical submission dates."""
from alembic import op
import sqlalchemy as sa
revision = "e6d105workspace"
down_revision = "d6d105preparation"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("case", sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("case", sa.Column("survivor_alias", sa.String(120), nullable=True))
    op.add_column("case", sa.Column("issue_type", sa.String(150), nullable=True))
    op.add_column("case", sa.Column("priority", sa.String(10), nullable=True))

def downgrade():
    for column in ["priority", "issue_type", "survivor_alias", "submitted_at"]:
        op.drop_column("case", column)
