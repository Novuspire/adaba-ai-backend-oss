"""Owner-private, idempotent AI event suggestion runs."""
from alembic import op
import sqlalchemy as sa
revision='p6d105suggestions'
down_revision='o6d105story'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('case_timeline_suggestion',
        sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('date_added',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.Column('last_updated',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.Column('case_id',sa.Uuid(),sa.ForeignKey('case.id',ondelete='CASCADE'),nullable=False),
        sa.Column('input_digest',sa.String(64),nullable=False),
        sa.Column('status',sa.String(20),nullable=False),
        sa.Column('model_id',sa.String(200),nullable=False),
        sa.Column('events',sa.JSON(),nullable=False),
        sa.Column('attempts',sa.Integer(),nullable=False),
        sa.UniqueConstraint('case_id','input_digest'))
    op.create_index('ix_case_timeline_suggestion_case_id','case_timeline_suggestion',['case_id'])

def downgrade():
    op.drop_table('case_timeline_suggestion')
