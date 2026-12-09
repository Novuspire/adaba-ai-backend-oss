"""Organization upload defaults and document-level jurisdiction overrides."""
from alembic import op
import sqlalchemy as sa

revision = "c6d130libraryjurisdictions"
down_revision = "b6d130triagesources"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "library_preferences",
        sa.Column("organization_key", sa.String(64), primary_key=True),
        sa.Column("default_jurisdiction", sa.String(100)),
    )
    op.add_column("legal_reference", sa.Column("jurisdiction_override", sa.String(100)))


def downgrade():
    op.drop_column("legal_reference", "jurisdiction_override")
    op.drop_table("library_preferences")
