"""Private testimony review and evidence context review history."""
from alembic import op
import sqlalchemy as sa
revision='n6d105reviews'
down_revision='m6d105timeline'
branch_labels=None
depends_on=None

def upgrade():
    stamps=lambda:[sa.Column('id',sa.Uuid(),primary_key=True),sa.Column('date_added',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),sa.Column('last_updated',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False)]
    op.create_table('case_testimony_review',*stamps(),
        sa.Column('case_id',sa.Uuid(),sa.ForeignKey('case.id',ondelete='CASCADE'),nullable=False),
        sa.Column('reviewer_id',sa.Uuid(),sa.ForeignKey('user.id',ondelete='CASCADE'),nullable=False),
        sa.Column('version',sa.Integer(),nullable=False),sa.Column('private_notes',sa.String(500),nullable=False),
        sa.Column('reviewed_at',sa.DateTime(timezone=True)),sa.UniqueConstraint('case_id','reviewer_id'))
    op.create_table('case_evidence_review',*stamps(),
        sa.Column('case_id',sa.Uuid(),sa.ForeignKey('case.id',ondelete='CASCADE'),nullable=False),
        sa.Column('evidence_id',sa.Uuid(),sa.ForeignKey('case_evidence.id',ondelete='CASCADE'),nullable=False),
        sa.Column('reviewer_id',sa.Uuid(),sa.ForeignKey('user.id',ondelete='SET NULL')),
        sa.Column('status',sa.String(20),nullable=False),sa.Column('context_request',sa.Text(),nullable=False),
        sa.Column('assignment_revision',sa.String(36)))
    for table,columns in [('case_testimony_review',['case_id','reviewer_id']),('case_evidence_review',['case_id','evidence_id','reviewer_id'])]:
        for column in columns:op.create_index('ix_'+table+'_'+column,table,[column])

def downgrade():
    op.drop_table('case_evidence_review');op.drop_table('case_testimony_review')
