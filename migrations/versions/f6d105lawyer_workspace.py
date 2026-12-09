"""Persist assignment review and invalidate it after reassignment."""
from alembic import op
import sqlalchemy as sa
revision = "f6d105lawyer"
down_revision = "e6d105workspace"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("case", sa.Column("assignment_revision", sa.String(36), nullable=True))
    op.create_table("lawyer_assignment_review",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("date_added", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_updated", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reviewer_id", sa.Uuid(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("case_hash_key", sa.String(64), nullable=False),
        sa.Column("assignment_revision", sa.String(36), nullable=True))
    op.create_index("ix_lawyer_assignment_review_case_id", "lawyer_assignment_review", ["case_id"])
    op.create_index("ix_lawyer_assignment_review_reviewer_id", "lawyer_assignment_review", ["reviewer_id"])

def downgrade():
    op.drop_table("lawyer_assignment_review")
    op.drop_column("case", "assignment_revision")
