"""Durable direct-to-storage private-library upload jobs."""
from alembic import op
import sqlalchemy as sa
revision = 's6d109library'
down_revision = 'r6d106lawyeryear'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('library_upload',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('date_added', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('last_updated', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('uploader_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('organization_key', sa.String(64), nullable=False),
        sa.Column('filename', sa.String(150), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('sha256', sa.String(64), nullable=False),
        sa.Column('bucket', sa.String(255), nullable=False),
        sa.Column('region', sa.String(40), nullable=False),
        sa.Column('storage_key', sa.String(300), nullable=False),
        sa.Column('store_id', sa.String(100), nullable=False),
        sa.Column('status', sa.String(24), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('processing_at', sa.DateTime(timezone=True)),
        sa.Column('receipt_id', sa.String(200)),
        sa.Column('error_code', sa.String(50)))
    for column in ['uploader_id', 'organization_key', 'status']:
        op.create_index('ix_library_upload_' + column, 'library_upload', [column])

def downgrade():
    op.drop_table('library_upload')
