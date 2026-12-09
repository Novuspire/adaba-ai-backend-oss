"""Separate, append-only completeness and safeguarding review records."""
from alembic import op
import sqlalchemy as sa
revision='y6d123framework'
down_revision='x6d116resources'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('case_framework_review',
        sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('date_added',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.Column('last_updated',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.Column('case_id',sa.Uuid(),sa.ForeignKey('case.id',ondelete='CASCADE'),nullable=False,index=True),
        sa.Column('reviewer_id',sa.Uuid(),sa.ForeignKey('user.id',ondelete='SET NULL'),nullable=True,index=True),
        sa.Column('version',sa.Integer(),nullable=False),sa.Column('policy_version',sa.String(80),nullable=False),
        sa.Column('snapshot_digest',sa.String(64),nullable=False),sa.Column('findings',sa.JSON(),nullable=False),sa.Column('result',sa.JSON(),nullable=False),
        sa.UniqueConstraint('case_id','version'))

def downgrade():op.drop_table('case_framework_review')
