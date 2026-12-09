"""Per-user dashboard notification preferences and read receipts."""
from alembic import op
import sqlalchemy as sa
revision='l6d105workspace'
down_revision='k6d105feedback'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('workspace_preference',
        sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('date_added',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.Column('last_updated',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.Column('user_id',sa.Uuid(),sa.ForeignKey('user.id',ondelete='CASCADE'),nullable=False),
        sa.Column('notifications',sa.JSON(),nullable=False),sa.Column('read_events',sa.JSON(),nullable=False))
    op.create_index('ix_workspace_preference_user_id','workspace_preference',['user_id'],unique=True)


def downgrade():
    op.drop_index('ix_workspace_preference_user_id',table_name='workspace_preference')
    op.drop_table('workspace_preference')
