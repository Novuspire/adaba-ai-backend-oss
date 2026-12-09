"""Allow staff to pause individual legal sources for case triage."""
from alembic import op
import sqlalchemy as sa

revision = "b6d130triagesources"
down_revision = "a6d130libraryfiles"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("legal_reference", sa.Column(
        "use_for_triage", sa.Boolean(), nullable=False, server_default=sa.true(),
    ))


def downgrade():
    op.drop_column("legal_reference", "use_for_triage")
