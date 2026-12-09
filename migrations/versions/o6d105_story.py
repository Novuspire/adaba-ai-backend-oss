"""Preserve survivor story confirmations and private drafts."""
from alembic import op
import sqlalchemy as sa
revision = 'o6d105story'
down_revision = 'n6d105reviews'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('case_story_revision',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('date_added', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('last_updated', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('case_id', sa.Uuid(), sa.ForeignKey('case.id', ondelete='CASCADE'), nullable=False),
        sa.Column('author_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='SET NULL')),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('confirmed', sa.Boolean(), nullable=False),
        sa.UniqueConstraint('case_id', 'version'))
    op.create_index('ix_case_story_revision_case_id', 'case_story_revision', ['case_id'])
    op.create_index('ix_case_story_revision_author_id', 'case_story_revision', ['author_id'])

def downgrade():
    op.drop_table('case_story_revision')
