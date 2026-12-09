"""Durable, owner-reviewed background recordings."""
from alembic import op
import sqlalchemy as sa
revision = 'v6d116background'
down_revision = 'u6d115support'
branch_labels = depends_on = None

def upgrade():
    op.create_table('recording_session',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('date_added', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('last_updated', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('consent_id', sa.Uuid(), sa.ForeignKey('case_consent.id'), nullable=False),
        sa.Column('case_id', sa.Uuid(), sa.ForeignKey('case.id', ondelete='CASCADE')),
        sa.Column('time_zone', sa.String(80), nullable=False, server_default='UTC'),
        sa.Column('section_count', sa.Integer()), sa.Column('status', sa.String(20), nullable=False),
        sa.Column('transcript', sa.Text()), sa.Column('ready_at', sa.DateTime(timezone=True)),
        sa.Column('applied_at', sa.DateTime(timezone=True)), sa.Column('error_code', sa.String(40)))
    op.add_column('case_story_revision', sa.Column('recorded_at', sa.DateTime(timezone=True)))
    op.add_column('case_story_revision', sa.Column('recorded_timezone', sa.String(80)))
    op.create_index('ix_recording_session_owner', 'recording_session', ['user_id', 'case_id'])
    for column in [sa.Column('result', sa.JSON()), sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('available_after', sa.DateTime(timezone=True)), sa.Column('lease_until', sa.DateTime(timezone=True)),
        sa.Column('lease_token', sa.String(36)), sa.Column('error_code', sa.String(40))]:
        op.add_column('transcription_job', column)
    op.create_index('ix_transcription_job_due', 'transcription_job', ['status','available_after'])

def downgrade():
    op.drop_index('ix_transcription_job_due', table_name='transcription_job')
    for name in ['result','attempts','available_after','lease_until','lease_token','error_code']:
        op.drop_column('transcription_job',name)
    op.drop_table('recording_session')
    op.drop_column('case_story_revision', 'recorded_at')
    op.drop_column('case_story_revision', 'recorded_timezone')
