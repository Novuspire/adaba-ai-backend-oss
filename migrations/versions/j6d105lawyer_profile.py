"""Lawyer profile completion controls eligibility for new assignments."""
from alembic import op
import sqlalchemy as sa
revision = 'j6d105profile'
down_revision = 'i6d105invitations'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('lawyer_profile',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('date_added', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('last_updated', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('user.id', ondelete='CASCADE'), unique=True, nullable=False),
        *[sa.Column(name, sa.String(length), nullable=False, server_default='') for name, length in
          [('country',100),('city',100),('professional_title',100),('practising_jurisdiction',150),('registration_body',150),('registration_number',100)]],
        sa.Column('verified_at', sa.DateTime(timezone=True)))
    op.create_index('ix_lawyer_profile_user_id','lawyer_profile',['user_id'])


def downgrade():
    op.drop_table('lawyer_profile')
