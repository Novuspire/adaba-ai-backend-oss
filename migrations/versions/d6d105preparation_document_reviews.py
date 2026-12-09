"""Version-specific internal case preparation reviews."""
from alembic import op
import sqlalchemy as sa

revision = "d6d105preparation"
down_revision = "c6d105reports"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("preparation_review",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("date_added", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_updated", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("assessment_id", sa.Uuid(), sa.ForeignKey("case_assessment.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reviewer_id", sa.Uuid(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reviewer_label", sa.String(255), nullable=False),
        sa.Column("document_type", sa.String(30), nullable=False),
        sa.Column("decision", sa.String(30), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("document_text", sa.Text(), nullable=False))
    op.create_index("ix_preparation_review_assessment_id", "preparation_review", ["assessment_id"])
    op.create_index("ix_preparation_review_reviewer_id", "preparation_review", ["reviewer_id"])


def downgrade():
    op.drop_table("preparation_review")
