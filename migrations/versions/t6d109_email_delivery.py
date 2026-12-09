"""Transactional case email delivery queue."""
from alembic import op
import sqlalchemy as sa
revision = 't6d109email'
down_revision = 's6d109library'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('email_delivery',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('date_added', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('last_updated', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('event_key', sa.String(255), unique=True, nullable=False),
        sa.Column('recipient_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('case_id', sa.Uuid(), sa.ForeignKey('case.id', ondelete='CASCADE')),
        sa.Column('ticket_id', sa.Uuid(), sa.ForeignKey('feedback_ticket.id', ondelete='CASCADE')),
        sa.Column('kind', sa.String(32), nullable=False),
        sa.Column('assignment_revision', sa.String(64)),
        sa.Column('message_id', sa.Uuid()),
        sa.Column('status', sa.String(24), nullable=False),
        sa.Column('available_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('provider_id', sa.String(255)))
    op.create_index('ix_email_delivery_status', 'email_delivery', ['status'])

def downgrade():
    op.drop_table('email_delivery')
