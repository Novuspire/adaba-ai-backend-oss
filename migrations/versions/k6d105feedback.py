"""Private, organization-scoped feedback tickets and screenshots."""
from alembic import op
import sqlalchemy as sa
revision = 'k6d105feedback'
down_revision = 'j6d105profile'
branch_labels = None
depends_on = None


def base_columns():
    return [sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('date_added', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('last_updated', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)]


def upgrade():
    op.create_table('feedback_ticket', *base_columns(),
        sa.Column('reporter_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('organization_key', sa.String(64), nullable=False),
        sa.Column('dashboard', sa.String(20), nullable=False),
        sa.Column('category', sa.String(30), nullable=False),
        sa.Column('title', sa.String(160), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('page_path', sa.String(500), nullable=False),
        sa.Column('app_version', sa.String(100), nullable=False),
        sa.Column('status', sa.String(30), nullable=False),
        sa.Column('assignee_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('request_digest', sa.String(64), nullable=False))
    op.create_table('feedback_entry', *base_columns(),
        sa.Column('ticket_id', sa.Uuid(), sa.ForeignKey('feedback_ticket.id', ondelete='CASCADE'), nullable=False),
        sa.Column('author_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('internal', sa.Boolean(), nullable=False),
        sa.Column('kind', sa.String(20), nullable=False))
    op.create_table('feedback_screenshot', *base_columns(),
        sa.Column('ticket_id', sa.Uuid(), sa.ForeignKey('feedback_ticket.id', ondelete='CASCADE'), nullable=False),
        sa.Column('filename', sa.String(255), nullable=False),
        sa.Column('storage_key', sa.Text(), nullable=False),
        sa.Column('bucket', sa.String(255), nullable=True),
        sa.Column('size_bytes', sa.Integer(), nullable=False))
    for table, columns in [('feedback_ticket',['reporter_id','organization_key','category','status']),
                           ('feedback_entry',['ticket_id']),('feedback_screenshot',['ticket_id'])]:
        for column in columns: op.create_index(f'ix_{table}_{column}', table, [column])


def downgrade():
    for name in ['feedback_screenshot','feedback_entry','feedback_ticket']: op.drop_table(name)
