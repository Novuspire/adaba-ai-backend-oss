"""Private survivor preferences outside the AI/legal-document context."""
from alembic import op
import sqlalchemy as sa

revision = 'z6d123intake'
down_revision = 'y6d123framework'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('case', sa.Column('survivor_intake', sa.JSON(), nullable=False, server_default='{}'))
    op.add_column('case', sa.Column('intake_version', sa.Integer(), nullable=False, server_default='0'))


def downgrade():
    op.drop_column('case', 'intake_version')
    op.drop_column('case', 'survivor_intake')
