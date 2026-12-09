"""Organization-curated survivor resources."""
from alembic import op
import sqlalchemy as sa
revision='x6d116resources'
down_revision='w6d116references'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('survivor_resource',
        sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('date_added',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.Column('last_updated',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.Column('organization_key',sa.String(64),nullable=False,index=True),
        sa.Column('author_id',sa.Uuid(),sa.ForeignKey('user.id',ondelete='SET NULL'),nullable=True,index=True),
        sa.Column('title',sa.String(160),nullable=False),sa.Column('description',sa.String(600),nullable=False),
        sa.Column('kind',sa.String(20),nullable=False),sa.Column('status',sa.String(20),nullable=False),
        sa.Column('content',sa.Text(),nullable=False),sa.Column('url',sa.String(2000),nullable=False),
        sa.Column('cover',sa.JSON(),nullable=True),sa.Column('document',sa.JSON(),nullable=True),sa.Column('version',sa.Integer(),nullable=False))

def downgrade(): op.drop_table('survivor_resource')
