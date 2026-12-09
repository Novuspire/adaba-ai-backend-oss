"""Staff-managed display titles for private library files."""
from alembic import op
import sqlalchemy as sa

revision = "a6d130libraryfiles"
down_revision = "z6d123intake"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "library_file_details",
        sa.Column("organization_key", sa.String(64), primary_key=True),
        sa.Column("store_id", sa.String(100), primary_key=True),
        sa.Column("document_id", sa.String(512), primary_key=True),
        sa.Column("display_title", sa.String(200)),
    )


def downgrade():
    op.drop_table("library_file_details")
