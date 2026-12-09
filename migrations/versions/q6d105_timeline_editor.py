"""Preserve owner-private timeline editor drafts."""
from alembic import op
import sqlalchemy as sa
revision = 'q6d105editor'
down_revision = 'p6d105suggestions'
branch_labels = None
depends_on = None

def upgrade():
    op.add_column('case_timeline_revision', sa.Column('editor_state', sa.JSON(), server_default='{}', nullable=False))

def downgrade():
    op.drop_column('case_timeline_revision', 'editor_state')
