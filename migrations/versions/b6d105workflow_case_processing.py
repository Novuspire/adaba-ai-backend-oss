"""Add staff access, assignments, jurisdiction context and durable triage jobs."""
from alembic import op
import sqlalchemy as sa

revision = "b6d105workflow"
down_revision = "a6d105consent"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("user") as batch:
        batch.add_column(sa.Column("role", sa.String(20), nullable=False, server_default="survivor"))
        batch.add_column(sa.Column("organization_key", sa.String(64), nullable=False, server_default="default"))
    with op.batch_alter_table("case") as batch:
        batch.add_column(sa.Column("organization_key", sa.String(64), nullable=False, server_default="default"))
        batch.add_column(sa.Column("assessment_context", sa.JSON(), nullable=False, server_default="{}"))
        batch.add_column(sa.Column("assigned_lawyer_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key("fk_case_assigned_lawyer_id_user", "user", ["assigned_lawyer_id"], ["id"], ondelete="SET NULL")
        batch.create_index("ix_case_assigned_lawyer_id", ["assigned_lawyer_id"])
    op.create_table("triage_job",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("date_added", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("last_updated", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("case.id", ondelete="CASCADE"), nullable=False),
        sa.Column("snapshot_digest", sa.String(64), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.String(36), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("available_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("error_code", sa.String(60), nullable=True),
        sa.Column("assessment_id", sa.Uuid(), sa.ForeignKey("case_assessment.id", ondelete="SET NULL"), nullable=True),
        sa.UniqueConstraint("case_id", "snapshot_digest"))
    for column in ["case_id", "status", "assessment_id"]:
        op.create_index(f"ix_triage_job_{column}", "triage_job", [column])


def downgrade():
    op.drop_table("triage_job")
    with op.batch_alter_table("case") as batch:
        batch.drop_index("ix_case_assigned_lawyer_id")
        batch.drop_constraint("fk_case_assigned_lawyer_id_user", type_="foreignkey")
        batch.drop_column("assigned_lawyer_id")
        batch.drop_column("assessment_context")
        batch.drop_column("organization_key")
    with op.batch_alter_table("user") as batch:
        batch.drop_column("organization_key")
        batch.drop_column("role")
