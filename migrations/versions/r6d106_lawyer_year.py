"""Store lawyer year of call without altering historical registration bodies."""
from alembic import op
import sqlalchemy as sa
revision = 'r6d106lawyeryear'
down_revision = 'q6d105editor'
branch_labels = None
depends_on = None
def upgrade():
    op.add_column('lawyer_profile', sa.Column('year_of_call', sa.String(4), server_default='', nullable=False))
def downgrade():
    op.drop_column('lawyer_profile', 'year_of_call')
