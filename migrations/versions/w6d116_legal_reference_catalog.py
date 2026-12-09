"""Legal reference details, retrieval checks and lawyer review history."""
from alembic import op
import sqlalchemy as sa
revision = 'w6d116references'
down_revision = 'v6d116background'
branch_labels = depends_on = None

def upgrade():
    op.create_table('legal_reviewer',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('date_added', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('last_updated', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('organization_key', sa.String(64), nullable=False),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('granted_by', sa.Uuid(), sa.ForeignKey('user.id', ondelete='SET NULL')),
        sa.Column('active', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.UniqueConstraint('organization_key','user_id'))
    op.create_index('ix_legal_reviewer_organization_key', 'legal_reviewer', ['organization_key'])
    op.create_table('legal_reference',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('date_added', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('last_updated', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('upload_id', sa.Uuid(), sa.ForeignKey('library_upload.id', ondelete='SET NULL'), unique=True),
        sa.Column('organization_key', sa.String(64), nullable=False), sa.Column('store_id', sa.String(100), nullable=False),
        sa.Column('details', sa.JSON(), nullable=False), sa.Column('revision', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('provider_metadata', sa.JSON()), sa.Column('provider_file_id', sa.String(300)),
        sa.Column('review_status', sa.String(30), nullable=False, server_default='draft'),
        sa.Column('verified_revision', sa.Integer()), sa.Column('verified_at', sa.DateTime(timezone=True)), sa.Column('passages', sa.JSON()),
        sa.Column('approved_revision', sa.Integer()), sa.Column('approved_at', sa.DateTime(timezone=True)),
        sa.Column('approved_by', sa.Uuid(), sa.ForeignKey('user.id', ondelete='SET NULL')),
        sa.Column('replaces_id', sa.Uuid(), sa.ForeignKey('legal_reference.id', ondelete='SET NULL')))
    op.create_index('ix_legal_reference_organization_key', 'legal_reference', ['organization_key'])
    op.create_index('ix_legal_reference_review_status', 'legal_reference', ['review_status'])
    op.create_table('legal_reference_event',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('date_added', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('last_updated', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('reference_id', sa.Uuid(), sa.ForeignKey('legal_reference.id', ondelete='CASCADE'), nullable=False),
        sa.Column('actor_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='SET NULL')),
        sa.Column('revision', sa.Integer(), nullable=False), sa.Column('action', sa.String(40), nullable=False), sa.Column('details', sa.JSON(), nullable=False))
    op.create_index('ix_legal_reference_event_reference_id', 'legal_reference_event', ['reference_id'])
    # Older receipts have no confirmed provider labels. Preserve them as unclassified drafts.
    op.execute("""INSERT INTO legal_reference(id, upload_id, organization_key, store_id, details, revision, review_status)
        SELECT id, id, organization_key, store_id,
        json_build_object('source_title',filename,'jurisdiction','','issue_types',json_build_array(),'source_version','','provision','','source_type','law','fictional',false),
        1, 'draft' FROM library_upload""")

def downgrade():
    op.drop_table('legal_reference_event')
    op.drop_table('legal_reference')
    op.drop_table('legal_reviewer')
