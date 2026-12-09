"""Store the survivor's default alias for new reports."""
from alembic import op
import sqlalchemy as sa

revision = "d6d130survivoralias"
down_revision = "c6d130libraryjurisdictions"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("user", sa.Column("survivor_alias", sa.String(120)))


def downgrade():
    op.drop_column("user", "survivor_alias")
