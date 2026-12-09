"""Survivor chronology review history."""
from alembic import op
import sqlalchemy as sa
revision = 'm6d105timeline'
down_revision = 'l6d105workspace'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('case_timeline_revision',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('date_added', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('last_updated', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('case_id', sa.Uuid(), sa.ForeignKey('case.id', ondelete='CASCADE'), nullable=False),
        sa.Column('author_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='SET NULL')),
        sa.Column('assessment_id', sa.Uuid(), sa.ForeignKey('case_assessment.id', ondelete='SET NULL')),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(24), nullable=False),
        sa.Column('events', sa.JSON(), nullable=False),
        sa.UniqueConstraint('case_id', 'version'))
    for column in ['case_id', 'author_id', 'assessment_id']:
        op.create_index('ix_case_timeline_revision_' + column, 'case_timeline_revision', [column])

def downgrade():
    op.drop_table('case_timeline_revision')
