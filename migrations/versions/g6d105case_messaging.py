"""Assignment-specific case conversations and retry-safe text messages."""
from alembic import op
import sqlalchemy as sa
revision = 'g6d105messages'
down_revision = 'f6d105lawyer'
branch_labels = None
depends_on = None

def upgrade():
    op.add_column('conversation',sa.Column('case_thread_key',sa.String(160),nullable=True))
    op.create_index('uq_conversation_case_thread_key','conversation',['case_thread_key'],unique=True)
    op.add_column('message',sa.Column('client_request_id',sa.String(36),nullable=True))
    op.create_index('uq_message_client_request_id','message',['client_request_id'],unique=True)

def downgrade():
    op.drop_index('uq_message_client_request_id',table_name='message')
    op.drop_column('message','client_request_id')
    op.drop_index('uq_conversation_case_thread_key',table_name='conversation')
    op.drop_column('conversation','case_thread_key')
