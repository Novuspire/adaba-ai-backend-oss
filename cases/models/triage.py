"""Persistence for consent and internal, versioned AI drafts."""
from uuid import UUID
from sqlalchemy import JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from constants.models import TableNames
from includes.models import AbstractBaseModel, fk_column


class CaseConsent(AbstractBaseModel):
    __tablename__ = "case_consent"
    user_id: Mapped[UUID] = fk_column(f"{TableNames.USER}.id")
    version: Mapped[str] = mapped_column(String(40), nullable=False)
    acknowledgements: Mapped[dict] = mapped_column(JSON, nullable=False)


class CaseAssessment(AbstractBaseModel):
    __tablename__ = "case_assessment"
    __table_args__ = (UniqueConstraint("case_id", "input_digest"),)
    case_id: Mapped[UUID] = fk_column(f"{TableNames.CASE}.id")
    consent_id: Mapped[UUID] = fk_column("case_consent.id", ondelete="RESTRICT")
    input_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    model_id: Mapped[str] = mapped_column(String(255), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(80), nullable=False)
    context: Mapped[dict] = mapped_column(JSON, nullable=False)
    result: Mapped[dict] = mapped_column(JSON, nullable=False)


class PreparationReview(AbstractBaseModel):
    """Append-only review snapshots; generated assessments remain immutable."""
    __tablename__ = "preparation_review"
    assessment_id: Mapped[UUID] = fk_column("case_assessment.id")
    reviewer_id: Mapped[UUID | None] = fk_column(f"{TableNames.USER}.id", nullable=True, ondelete="SET NULL")
    reviewer_label: Mapped[str] = mapped_column(String(255), nullable=False)
    document_type: Mapped[str] = mapped_column(String(30), nullable=False)
    decision: Mapped[str] = mapped_column(String(30), nullable=False)
    notes: Mapped[str] = mapped_column(Text(), nullable=False, default="")
    document_text: Mapped[str] = mapped_column(Text(), nullable=False)
    reviewed_violations: Mapped[list[dict] | None] = mapped_column(JSON, nullable=True)


class LawyerAssignmentReview(AbstractBaseModel):
    __tablename__ = "lawyer_assignment_review"
    case_id: Mapped[UUID] = fk_column("case.id", nullable=False, ondelete="CASCADE")
    reviewer_id: Mapped[UUID] = fk_column("user.id", nullable=False, ondelete="CASCADE")
    case_hash_key: Mapped[str] = mapped_column(String(64), nullable=False)
    assignment_revision: Mapped[str | None] = mapped_column(String(36), nullable=True)
