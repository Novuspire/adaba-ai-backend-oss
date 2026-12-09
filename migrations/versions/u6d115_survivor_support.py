"""Survivor check-ins and owner-bound transcription jobs."""
from alembic import op
import sqlalchemy as sa
revision = 'u6d115support'
down_revision = 't6d109email'
branch_labels = depends_on = None

def upgrade():
    op.add_column('case', sa.Column('last_checkin_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table('transcription_job',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('date_added', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('last_updated', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('consent_id', sa.Uuid(), sa.ForeignKey('case_consent.id'), nullable=False),
        sa.Column('case_id', sa.Uuid(), sa.ForeignKey('case.id', ondelete='CASCADE')),
        sa.Column('sha256', sa.String(64), nullable=False),
        sa.Column('recording_id', sa.Uuid(), nullable=False),
        sa.Column('chunk_index', sa.Integer(), nullable=False),
        sa.Column('storage_key', sa.String(300), nullable=False),
        sa.Column('bucket', sa.String(255), nullable=False),
        sa.UniqueConstraint('user_id', 'recording_id', 'chunk_index'),
        sa.Column('upload_id', sa.String(255), nullable=False),
        sa.Column('provider_job_id', sa.String(255)),
        sa.Column('status', sa.String(32), nullable=False))

def downgrade():
    op.drop_table('transcription_job')
    op.drop_column('case', 'last_checkin_at')
