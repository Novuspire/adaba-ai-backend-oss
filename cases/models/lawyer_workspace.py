from datetime import datetime
from uuid import UUID
from sqlalchemy import DateTime, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel, fk_column

class TestimonyReview(AbstractBaseModel):
    __tablename__ = 'case_testimony_review'
    __table_args__ = (UniqueConstraint('case_id', 'reviewer_id'),)
    case_id: Mapped[UUID] = fk_column('case.id')
    reviewer_id: Mapped[UUID] = fk_column('user.id')
    version: Mapped[int] = mapped_column(default=1, nullable=False)
    private_notes: Mapped[str] = mapped_column(String(500), default='', nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

class EvidenceReview(AbstractBaseModel):
    __tablename__ = 'case_evidence_review'
    case_id: Mapped[UUID] = fk_column('case.id')
    evidence_id: Mapped[UUID] = fk_column('case_evidence.id')
    reviewer_id: Mapped[UUID | None] = fk_column('user.id', nullable=True, ondelete='SET NULL')
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    context_request: Mapped[str] = mapped_column(Text(), default='', nullable=False)
    assignment_revision: Mapped[str | None] = mapped_column(String(36), nullable=True)
