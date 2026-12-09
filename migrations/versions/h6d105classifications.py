"""Preserve structured lawyer corrections in immutable review snapshots."""
from alembic import op
import sqlalchemy as sa
revision='h6d105classify'
down_revision='g6d105messages'
branch_labels=None
depends_on=None

def upgrade():
    op.add_column('preparation_review',sa.Column('reviewed_violations',sa.JSON(),nullable=True))

def downgrade():
    op.drop_column('preparation_review','reviewed_violations')
