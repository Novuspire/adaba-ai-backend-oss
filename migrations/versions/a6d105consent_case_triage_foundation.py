"""Add consent receipts and internal assessment records."""
from alembic import op
import sqlalchemy as sa

revision = "a6d105consent"
down_revision = "e0e9e0095a01"
branch_labels = None
depends_on = None


def timestamps():
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("date_added", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("last_updated", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def upgrade():
    op.create_table("case_consent", *timestamps(),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.String(40), nullable=False),
        sa.Column("acknowledgements", sa.JSON(), nullable=False))
    op.create_index("ix_case_consent_user_id", "case_consent", ["user_id"])
    with op.batch_alter_table("case") as batch:
        batch.add_column(sa.Column("submission_consent_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key("fk_case_submission_consent_id_case_consent", "case_consent", ["submission_consent_id"], ["id"], ondelete="RESTRICT")
        batch.create_index("ix_case_submission_consent_id", ["submission_consent_id"])
    op.create_table("case_assessment", *timestamps(),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case.id", ondelete="CASCADE"), nullable=False),
        sa.Column("consent_id", sa.Uuid(), sa.ForeignKey("case_consent.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("input_digest", sa.String(64), nullable=False),
        sa.Column("model_id", sa.String(255), nullable=False),
        sa.Column("prompt_version", sa.String(80), nullable=False),
        sa.Column("context", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.UniqueConstraint("case_id", "input_digest"))
    op.create_index("ix_case_assessment_case_id", "case_assessment", ["case_id"])
    op.create_index("ix_case_assessment_consent_id", "case_assessment", ["consent_id"])


def downgrade():
    op.drop_table("case_assessment")
    with op.batch_alter_table("case") as batch:
        batch.drop_index("ix_case_submission_consent_id")
        batch.drop_constraint("fk_case_submission_consent_id_case_consent", type_="foreignkey")
        batch.drop_column("submission_consent_id")
    op.drop_table("case_consent")
