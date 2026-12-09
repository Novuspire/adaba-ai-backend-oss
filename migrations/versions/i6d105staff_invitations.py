"""Add expiring staff invitations."""
from alembic import op
import sqlalchemy as sa
revision = 'i6d105invitations'
down_revision = 'h6d105classify'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('staff_invitation',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('date_added', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('last_updated', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('email', sa.String(255), nullable=False, unique=True),
        sa.Column('role', sa.String(20), nullable=False),
        sa.Column('organization_key', sa.String(64), nullable=False),
        sa.Column('token_hash', sa.String(64), nullable=False, unique=True),
        sa.Column('invited_by_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_sent_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('accepted_at', sa.DateTime(timezone=True)),
        sa.Column('revoked_at', sa.DateTime(timezone=True)))
    op.create_index('ix_staff_invitation_organization_key', 'staff_invitation', ['organization_key'])


def downgrade():
    op.drop_table('staff_invitation')
